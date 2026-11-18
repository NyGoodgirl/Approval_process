"""Retention — trim old rows from the append-only log tables down to about a year.

Only the two ever-growing log/audit tables are trimmed by age, plus finished
snapshots (see _purge_snapshot). Live state and approved data are left alone:

    approval.scan_load_log   anchor = finished_at
    approval.approval_log    anchor = received_at
    approval.approval_snapshot_header / approval_snapshot
                             anchor = captured_at, only for requests whose
                             lifecycle is over (REJECTED/EXPIRED or LOADED)

All timestamps are Thai time (ICT); the cutoff uses DATEADD(HOUR, 7, SYSUTCDATETIME()).

Deletion runs in batches, each its own short transaction, so the transaction log
and locks don't balloon. dry-run just counts the matching rows.

Run:
  py src/retention_purge.py                 # delete, keep 365 days
  py src/retention_purge.py --dry-run       # count only
  py src/retention_purge.py --days 180
  py src/retention_purge.py --batch-size 10000
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
import wide_layout as wl  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")

# กันเผลอตั้ง RETENTION_DAYS เล็กเกินแล้วล้างเกือบหมด
_MIN_DAYS = 30
_DEFAULT_DAYS = 365
_DEFAULT_BATCH = 5000

# whitelist ตารางกับคอลัมน์เวลา hard-code ไว้กันเผลอชี้ไปตารางอื่น
_TARGETS = (
    (f"{_SCHEMA}.scan_load_log", "finished_at"),
    (f"{_SCHEMA}.approval_log", "received_at"),
)

# snapshot ใช้กติกาแยก ดูที่ _purge_snapshot
_SNAP_HEADER = f"{_SCHEMA}.approval_snapshot_header"
_SNAP_ROWS = f"{_SCHEMA}.approval_snapshot"
_STATUS = f"{_SCHEMA}.approval_status"


def _count_expired(cur, table: str, anchor: str, days: int) -> int:
    """Count rows older than the cutoff; used by dry-run."""
    cur.execute(
        f"SELECT COUNT(*) FROM {table} "
        f"WHERE {anchor} < DATEADD(DAY, -?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        days,
    )
    return int(cur.fetchone()[0])


def _purge_table(
    conn, table: str, anchor: str, *, days: int, batch_size: int,
    max_batches: int, dry_run: bool,
) -> dict:
    """Purge one table and return a summary dict."""
    cur = conn.cursor()
    matched = _count_expired(cur, table, anchor, days)

    if dry_run:
        return {
            "table": table, "anchor": anchor, "matched": matched,
            "deleted": 0, "batches": 0, "dry_run": True,
        }

    deleted = 0
    batches = 0
    # ลบทีละ batch แต่ละ batch คือ transaction สั้น ๆ
    while True:
        if max_batches and batches >= max_batches:
            break
        cur.execute(
            f"DELETE TOP (?) FROM {table} "
            f"WHERE {anchor} < DATEADD(DAY, -?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
            batch_size, days,
        )
        n = cur.rowcount
        conn.commit()
        if n <= 0:
            break
        deleted += n
        batches += 1

    return {
        "table": table, "anchor": anchor, "matched": matched,
        "deleted": deleted, "batches": batches, "dry_run": False,
    }


def _snapshot_lifecycle_predicate() -> str:
    """Predicate for headers safe to delete: the request has finished its lifecycle.

    Only snapshots for requests that are REJECTED/EXPIRED or APPROVED+LOADED can
    go. PENDING or APPROVED-but-not-yet-LOADED are kept since merge still needs
    them. Joins approval_status on (cycle_id, request_id) with CS_AS collation.
    """
    coll = "COLLATE Latin1_General_100_CS_AS"
    return (
        f"EXISTS (SELECT 1 FROM {_STATUS} st "
        # cycle_id ของ header เป็น Thai_CI_AS แต่ของ status เป็น CS_AS: ต้องระบุ COLLATE
        # ทั้งสองคู่ ไม่งั้น SQL Server ฟ้อง collation conflict และ retention ล้มทั้งงาน
        f"  WHERE st.cycle_id = h.cycle_id {coll} "
        f"    AND st.request_id = h.request_id {coll} "
        f"    AND (st.status IN ('REJECTED','EXPIRED') "
        f"         OR (st.status = 'APPROVED' AND st.load_status = 'LOADED')))"
    )


def _purge_snapshot(conn, *, days: int, batch_size: int, max_batches: int,
                    dry_run: bool) -> dict:
    """Purge snapshots by lifecycle: find eligible headers, delete rows, then headers.

    Separate from _purge_table because it joins approval_status to check the
    lifecycle and must delete rows before headers to respect the FK. Anchor is
    header.captured_at.
    """
    lifecycle = _snapshot_lifecycle_predicate()
    cutoff = "DATEADD(DAY, -?, DATEADD(HOUR, 7, SYSUTCDATETIME()))"
    cur = conn.cursor()

    # ตาราง snapshot แบบ WIDE (1 ตารางต่อระบบ) ที่มีอยู่จริง — ต้องลบแถวพวกนี้ก่อนลบ header
    # ไม่งั้น FK จาก header จะทำให้ลบไม่ได้ (ชื่อตารางมาจาก whitelist ใน wide_layout.TABLES)
    wide_tables = [snap for snap, _tgt in wl.TABLES.values() if wl.table_exists(cur, snap)]

    # นับ header ที่เข้าเกณฑ์
    cur.execute(
        f"SELECT COUNT(*) FROM {_SNAP_HEADER} h "
        f"WHERE h.captured_at < {cutoff} AND {lifecycle}", days)
    matched = int(cur.fetchone()[0])

    if dry_run:
        return {"table": _SNAP_HEADER, "anchor": "captured_at(by-lifecycle)",
                "matched": matched, "deleted": 0, "batches": 0, "dry_run": True}

    deleted_headers = 0
    batches = 0
    while True:
        if max_batches and batches >= max_batches:
            break
        # เลือก header เป็นก้อน ลบ rows ก่อนแล้วค่อยลบ header
        cur.execute(
            f"SELECT TOP (?) h.snapshot_header_id FROM {_SNAP_HEADER} h "
            f"WHERE h.captured_at < {cutoff} AND {lifecycle}",
            batch_size, days)
        ids = [int(r[0]) for r in cur.fetchall()]
        if not ids:
            break
        placeholders = ",".join("?" for _ in ids)
        cur.execute(
            f"DELETE FROM {_SNAP_ROWS} WHERE snapshot_header_id IN ({placeholders})", *ids)
        for wide_snap in wide_tables:
            cur.execute(
                f"DELETE FROM {wide_snap} WHERE snapshot_header_id IN ({placeholders})", *ids)
        cur.execute(
            f"DELETE FROM {_SNAP_HEADER} WHERE snapshot_header_id IN ({placeholders})", *ids)
        conn.commit()
        deleted_headers += len(ids)
        batches += 1

    return {"table": _SNAP_HEADER, "anchor": "captured_at(by-lifecycle)",
            "matched": matched, "deleted": deleted_headers, "batches": batches,
            "dry_run": False}


def purge(
    *, days: int = _DEFAULT_DAYS, batch_size: int = _DEFAULT_BATCH,
    max_batches: int = 0, dry_run: bool = False,
) -> dict:
    """Purge the log tables by time and the snapshots by lifecycle; return the combined result."""
    if days < _MIN_DAYS:
        raise SystemExit(
            f"RETENTION_DAYS={days} ต่ำกว่าขั้นต่ำ {_MIN_DAYS} วัน — ปฏิเสธ "
            f"(กันล้างข้อมูลเกินตั้งใจ). ถ้าตั้งใจจริงต้องแก้ _MIN_DAYS ในโค้ด."
        )
    if batch_size < 1:
        raise SystemExit("batch-size ต้อง >= 1")

    results = []
    with connect() as conn:
        for table, anchor in _TARGETS:
            results.append(
                _purge_table(
                    conn, table, anchor,
                    days=days, batch_size=batch_size,
                    max_batches=max_batches, dry_run=dry_run,
                )
            )
        # snapshot ใช้ path แยก
        results.append(
            _purge_snapshot(
                conn, days=days, batch_size=batch_size,
                max_batches=max_batches, dry_run=dry_run,
            )
        )

    return {
        "days": days, "batch_size": batch_size, "dry_run": dry_run,
        "tables": results,
        "total_matched": sum(r["matched"] for r in results),
        "total_deleted": sum(r["deleted"] for r in results),
    }


def _print_summary(summary: dict) -> None:
    mode = "DRY-RUN (ไม่ลบจริง)" if summary["dry_run"] else "PURGE"
    print(f"[retention] {mode} — เก็บ {summary['days']} วัน · batch {summary['batch_size']}")
    for r in summary["tables"]:
        if summary["dry_run"]:
            print(f"  - {r['table']:40s} จะลบ {r['matched']:>8,} แถว (anchor={r['anchor']})")
        else:
            print(
                f"  - {r['table']:40s} ลบแล้ว {r['deleted']:>8,} / เข้าเกณฑ์ตอนเริ่ม "
                f"{r['matched']:,} ({r['batches']} batches)"
            )
    key = "total_matched" if summary["dry_run"] else "total_deleted"
    label = "รวมที่จะลบ" if summary["dry_run"] else "รวมลบแล้ว"
    print(f"  = {label}: {summary[key]:,} แถว")


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="ล้างแถวเก่าของ append-only tables (scan_load_log, approval_log)."
    )
    parser.add_argument(
        "--days", type=int,
        default=int(os.environ.get("RETENTION_DAYS", _DEFAULT_DAYS)),
        help=f"เก็บกี่วันล่าสุด (default {_DEFAULT_DAYS}, ขั้นต่ำ {_MIN_DAYS})",
    )
    parser.add_argument(
        "--batch-size", type=int,
        default=int(os.environ.get("RETENTION_BATCH_SIZE", _DEFAULT_BATCH)),
        help=f"ลบทีละกี่แถวต่อ batch (default {_DEFAULT_BATCH})",
    )
    parser.add_argument(
        "--max-batches", type=int, default=0,
        help="จำกัดจำนวน batch ต่อตาราง (0 = ไม่จำกัด, ลบจนหมด)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="นับแถวที่จะลบ (ไม่ลบจริง)",
    )
    args = parser.parse_args(argv)

    try:
        summary = purge(
            days=args.days, batch_size=args.batch_size,
            max_batches=args.max_batches, dry_run=args.dry_run,
        )
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover
        print(f"[retention] ERROR: {exc}", file=sys.stderr)
        return 1

    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
