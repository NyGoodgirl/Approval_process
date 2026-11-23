"""Snapshot-on-send: clone the full (source, company) picture when a card is sent.

Whatever set the approver saw is the exact set we merge on approve. The clone
copies rows from the ODS table pointed to by source_registry.src_view into a
header row (approval_snapshot_header) and the detail rows (approval_snapshot).

The copy is a single INSERT ... SELECT under snapshot isolation, so it reads one
point in time even if the ODS changes underneath. It trims record_name and
record_status and casts to canonical types. Cloning the same scope twice is a
no-op thanks to the unique constraint, and an empty source (row_count=0) is
distinct from having no header at all.

API:
  clone_on_send(...) -> dict
  get_header(...)     -> header dict or None
  count_rows(...)     -> int
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
import wide_layout as wl  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_REG = f"[{_SCHEMA}].[source_registry]"
_HEADER = f"[{_SCHEMA}].[approval_snapshot_header]"
_ROWS = f"[{_SCHEMA}].[approval_snapshot]"

_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
# ตรวจชื่อตาราง ODS จาก config กัน injection
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")

_COLL = "COLLATE Latin1_General_100_CS_AS"


def _t(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


def _is_unique_violation(exc: Exception) -> bool:
    """Whether the exception is a SQL Server unique/PK violation (2627 or 2601)."""
    text = str(exc)
    return "2627" in text or "2601" in text


def _q(name: str) -> str:
    """Quote a table identifier that came from config, safely."""
    if not _IDENT_RE.fullmatch(name or ""):
        raise ValueError(f"unsafe identifier from config: {name!r}")
    return ".".join(f"[{p}]" for p in name.split("."))


def _get_src_table(cur, source_key: str) -> Optional[str]:
    """The ODS table that src_view points to, or None if there is no active config."""
    cur.execute(
        f"SELECT src_view FROM {_REG} WHERE source_key = ? AND active = 1", source_key)
    r = cur.fetchone()
    if r is None or not r[0]:
        return None
    return r[0].strip()


def _set_snapshot_isolation(conn) -> None:
    """Turn on snapshot isolation before any transaction starts.

    SQL Server rejects the switch once a transaction is open, so we set it while
    autocommit is on and let the caller open the transaction afterward. If the DB
    does not allow snapshot isolation we fail loudly rather than quietly fall back.
    """
    conn.autocommit = True
    cur = conn.cursor()
    try:
        cur.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
    except Exception as e:
        raise RuntimeError(
            "SNAPSHOT isolation ใช้ไม่ได้ — ต้องเปิด ALLOW_SNAPSHOT_ISOLATION บน DB ก่อน "
            f"(clone ปลอดภัยไม่ได้ถ้าไม่มี snapshot isolation): {type(e).__name__}: {e}"
        ) from e


def get_header(source_key: str, company: str, cycle: str, card_version: int,
               conn: Any = None) -> Optional[Dict[str, Any]]:
    """Return the header for a scope, or None when there is no snapshot."""
    own = conn is None
    if own:
        conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT snapshot_header_id, row_count, request_id, captured_at "
            f"FROM {_HEADER} WHERE cycle_id = ? AND source_key = ? {_COLL} "
            f"AND company_code = ? {_COLL} AND card_version = ?",
            cycle, _t(source_key), _t(company), int(card_version))
        r = cur.fetchone()
        if r is None:
            return None
        return {"snapshot_header_id": r[0], "row_count": r[1],
                "request_id": r[2], "captured_at": r[3]}
    finally:
        if own:
            conn.close()


def _rows_table_for(cur, source_key: Optional[str]) -> str:
    """The table holding this source's snapshot rows: the wide one or the shared 7-column one."""
    if source_key:
        cfg = wl.get_source_cfg(cur, source_key)
        if cfg is not None and cfg["layout"] == "WIDE":
            return wl.snapshot_table(cfg["source_system"])
    return _ROWS


def count_rows(snapshot_header_id: int, conn: Any = None,
               source_key: Optional[str] = None) -> int:
    """Count the actual rows of a snapshot, to cross-check header.row_count.

    Pass source_key for a WIDE source so the right table is counted.
    """
    own = conn is None
    if own:
        conn = connect()
    try:
        cur = conn.cursor()
        rows = _rows_table_for(cur, _t(source_key))
        cur.execute(
            f"SELECT COUNT(*) FROM {rows} WHERE snapshot_header_id = ?",
            int(snapshot_header_id))
        return int(cur.fetchone()[0])
    finally:
        if own:
            conn.close()


def _wide_status_counts(cur, system: str, source_key: str, company: str,
                        cycle: str, card_version: int) -> Dict[str, int]:
    """Active / New Joiner / Resigned for a WIDE snapshot, derived from dates.

    Month = the cycle month. Each person lands in exactly one bucket, in this order:
      Resigned    SAP (has employment_status_text): status is not 'Active' and
                  termination_date is in the month or empty.
                  NON_SAP: termination_reason = 'Resignation' and termination_date in the month.
      New Joiner  scg_hiring_date in the month
      Active      hired before the month and not terminated before the month
                  (SAP also needs employment_status_text = 'Active')
    People terminated before the month are in no bucket; NON_SAP retirees whose date is
    in or after the month still count as Active.
    Returns {} when the cycle is malformed or the snapshot lacks the needed columns.
    """
    if not _CYCLE_RE.fullmatch(cycle or ""):
        return {}
    table = wl.snapshot_table(system)
    have = set(wl.table_columns(cur, table))
    if not {"scg_hiring_date", "termination_date", "termination_reason"} <= have:
        return {}
    year, month = int(cycle[:4]), int(cycle[5:7])
    start = f"{year:04d}-{month:02d}-01"
    nxt = f"{year + (month == 12):04d}-{(month % 12) + 1:02d}-01"
    # CASE gives 0/1 even when a column is NULL (NOT of NULL would drop the row)
    if "employment_status_text" in have:
        # SAP: anyone whose status is not 'Active' has left. Count them when the exit
        # date is in the month, or when SAP gave no exit date at all.
        resigned = ("(CASE WHEN s.employment_status_text IS NOT NULL "
                    "AND LTRIM(RTRIM(s.employment_status_text)) <> N'Active' "
                    "AND (s.termination_date IS NULL "
                    "     OR (s.termination_date >= ? AND s.termination_date < ?)) "
                    "THEN 1 ELSE 0 END) = 1")
        active_extra = ("AND s.employment_status_text IS NOT NULL "
                        "AND LTRIM(RTRIM(s.employment_status_text)) = N'Active' ")
    else:
        # NON_SAP: no status column, so use the exit reason and date
        resigned = ("(CASE WHEN s.termination_reason = N'Resignation' "
                    "AND s.termination_date >= ? AND s.termination_date < ? THEN 1 ELSE 0 END) = 1")
        active_extra = ""
    cur.execute(
        "SELECT "
        f" SUM(CASE WHEN {resigned} THEN 1 ELSE 0 END), "
        f" SUM(CASE WHEN NOT ({resigned}) AND s.scg_hiring_date >= ? AND s.scg_hiring_date < ? "
        "          THEN 1 ELSE 0 END), "
        f" SUM(CASE WHEN NOT ({resigned}) AND s.scg_hiring_date < ? "
        "          AND (s.termination_date IS NULL OR s.termination_date >= ?) "
        f"          {active_extra}THEN 1 ELSE 0 END) "
        f"FROM {table} s WHERE s.cycle_id = ? AND s.source_key = ? {_COLL} "
        f"AND s.company_code = ? {_COLL} AND s.card_version = ?",
        start, nxt,              # Resigned: termination in month
        start, nxt, start, nxt,  # New Joiner: NOT resigned, hired in month
        start, nxt, start, start,  # Active: NOT resigned, hired before month, not terminated before
        cycle, source_key, company, int(card_version))
    r = cur.fetchone()
    if r is None:
        return {}
    resigned_n, new_n, active_n = (int(x or 0) for x in r)
    return {"Active": active_n, "New Joiner": new_n, "Resigned": resigned_n}


def summary_by_status(source_key: str, company: str, cycle: str, card_version: int,
                      conn: Any = None) -> Dict[str, int]:
    """Count records by status from the snapshot, for display on the card.

    Reads the snapshot, not live ODS, so it stays consistent with record_count.
    Returns {status: count}, or {} when there is no snapshot.
    A WIDE source has no status column, so the three statuses are derived from dates
    (see _wide_status_counts). It returns {} if the cycle or columns are unusable.
    """
    own = conn is None
    if own:
        conn = connect()
    try:
        cur = conn.cursor()
        cfg = wl.get_source_cfg(cur, _t(source_key))
        if cfg is not None and cfg["layout"] == "WIDE":
            return _wide_status_counts(cur, cfg["source_system"], _t(source_key),
                                       _t(company), cycle, card_version)
        cur.execute(
            f"SELECT COALESCE(record_status, N'(NULL)') AS st, COUNT(*) AS n "
            f"FROM {_ROWS} WHERE cycle_id = ? AND source_key = ? {_COLL} "
            f"AND company_code = ? {_COLL} AND card_version = ? "
            f"GROUP BY record_status",
            cycle, _t(source_key), _t(company), int(card_version))
        return {str(r[0]): int(r[1]) for r in cur.fetchall()}
    finally:
        if own:
            conn.close()


def clone_on_send(*, source_key: str, company: str, cycle: str,
                  request_id: str, card_version: int) -> Dict[str, Any]:
    """Clone the full (source, company) picture now into the snapshot header and rows.

    Header insert and the INSERT ... SELECT run in one transaction under snapshot
    isolation. If the scope already has a header it is a no-op and returns the
    existing snapshot. status is CLONED for a fresh copy, ALREADY_EXISTS otherwise.
    """
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    source_key, company = _t(source_key), _t(company)
    request_id = _t(request_id)
    card_version = int(card_version)

    conn = connect()
    conn.autocommit = True
    try:
        cur = conn.cursor()

        # เช็คของเดิมและอ่าน config ในโหมด autocommit ก่อนเปิด txn
        existing = get_header(source_key, company, cycle, card_version, conn=conn)
        if existing is not None:
            return {"status": "ALREADY_EXISTS", "source_key": source_key,
                    "company": company, "cycle": cycle, "card_version": card_version,
                    "snapshot_header_id": existing["snapshot_header_id"],
                    "row_count": existing["row_count"]}

        cfg = wl.get_source_cfg(cur, source_key)
        if cfg is None:
            raise SystemExit(
                f"ไม่พบ src_view (ตาราง ODS) ของ source_key={source_key} ใน source_registry "
                f"(seed config ก่อน)")
        src_q = _q(cfg["src_view"])

        # WIDE: อ่านรายชื่อคอลัมน์จากตาราง snapshot และเช็คว่า view ตรงกัน (ก่อนเปิด txn)
        # แล้วเตรียมคำสั่ง copy ไว้ ส่วน CANONICAL ใช้คำสั่ง 7 คอลัมน์เดิมด้านล่าง
        wide_sql: Optional[str] = None
        rows_table = _ROWS
        if cfg["layout"] == "WIDE":
            rows_table = wl.snapshot_table(cfg["source_system"])
            data_cols = wl.snapshot_data_columns(cur, cfg["source_system"])
            wl.check_view_matches(cur, src_q, data_cols, cfg["id_col"])
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cfg["id_col"]):
                raise ValueError(f"unsafe id_col from config: {cfg['id_col']!r}")
            col_list = ", ".join(f"[{c}]" for c in data_cols)
            sel_list = ", ".join(f"s.[{c}]" for c in data_cols)
            wide_sql = (
                f"INSERT INTO {rows_table} "
                "(snapshot_header_id, cycle_id, source_key, company_code, card_version, "
                f" business_key, source_as_of, {col_list}) "
                "SELECT ?, ?, ?, ?, ?, "
                f"       CAST(LTRIM(RTRIM(s.[{cfg['id_col']}])) AS NVARCHAR(128)), "
                "       CAST(s.[_load_at] AS DATETIME2(3)), "
                f"       {sel_list} "
                f"FROM {src_q} s WHERE s.company_code = ?")

        # ตั้ง snapshot isolation ก่อนแล้วค่อยเปิด txn
        _set_snapshot_isolation(conn)
        conn.autocommit = False  # เริ่ม txn ใต้ snapshot isolation

        try:
            # ใส่ header ก่อน ตั้ง row_count=0 ไว้ แล้วค่อยอัปเดตหลังนับจริง
            cur.execute(
                f"INSERT INTO {_HEADER} "
                "(cycle_id, source_key, company_code, card_version, request_id, row_count) "
                "OUTPUT inserted.snapshot_header_id "
                "VALUES (?, ?, ?, ?, ?, 0)",
                cycle, source_key, company, card_version, request_id)
            header_id = int(cur.fetchone()[0])

            # คัดลอก rows ด้วย statement เดียว trim ชื่อ/สถานะ และ cast ชนิดให้ตรง
            # ดึงทั้ง company เพราะต้องใช้ตรวจ record ที่ถูกลบ
            if wide_sql is not None:
                cur.execute(wide_sql, header_id, cycle, source_key, company,
                            card_version, company)
            else:
                cur.execute(
                    f"INSERT INTO {_ROWS} "
                    "(snapshot_header_id, cycle_id, source_key, company_code, card_version, "
                    " business_key, record_name, record_status, effective_date, "
                    " attributes_json, source_as_of) "
                    "SELECT ?, ?, ?, ?, ?, "
                    "       CAST(s.business_key AS NVARCHAR(128)), "
                    "       CAST(LTRIM(RTRIM(s.record_name)) AS NVARCHAR(256)), "
                    "       CAST(LTRIM(RTRIM(s.record_status)) AS NVARCHAR(64)), "
                    "       CAST(s.effective_date AS DATE), "
                    "       s.attributes_json, "
                    "       CAST(s.source_as_of AS DATETIME2(3)) "
                    f"FROM {src_q} s WHERE s.company_code = ?",
                    header_id, cycle, source_key, company, card_version, company)
            row_count = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0

            # อัปเดต row_count จริงใน header ภายใน txn เดียวกัน
            cur.execute(
                f"UPDATE {_HEADER} SET row_count = ? WHERE snapshot_header_id = ?",
                int(row_count), header_id)

            conn.commit()
        except Exception as e:
            conn.rollback()
            # ถ้าอีกเธรด clone scope เดียวกันชนะไปก่อน ให้ถือเป็น no-op แล้วใช้ภาพเดิม
            if _is_unique_violation(e):
                existing = get_header(source_key, company, cycle, card_version, conn=conn)
                if existing is not None:
                    return {"status": "ALREADY_EXISTS", "source_key": source_key,
                            "company": company, "cycle": cycle, "card_version": card_version,
                            "snapshot_header_id": existing["snapshot_header_id"],
                            "row_count": existing["row_count"]}
            raise

        return {"status": "CLONED", "source_key": source_key, "company": company,
                "cycle": cycle, "card_version": card_version,
                "snapshot_header_id": header_id, "row_count": int(row_count)}
    except Exception:
        try:
            if not conn.autocommit:
                conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Clone ภาพ ODS ตอนส่งการ์ด (snapshot-on-send)")
    ap.add_argument("--source-key", required=True)
    ap.add_argument("--company", required=True, help="routing_value (รหัสบริษัท)")
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2027-01")
    ap.add_argument("--request-id", required=True)
    ap.add_argument("--card-version", type=int, default=1)
    a = ap.parse_args()
    r = clone_on_send(source_key=a.source_key, company=a.company, cycle=a.cycle,
                      request_id=a.request_id, card_version=a.card_version)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
