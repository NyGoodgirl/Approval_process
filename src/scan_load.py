"""Monthly scan — load APPROVED requests into the versioned target, tracking deletes.

One request is one company, and each company gets at most one APPROVED per
cycle (extras become SUPERSEDED, keeping the latest). Guards cover idempotency,
empty sources, duplicate keys, and over-threshold deletes (>20% and >10 rows).
It handles insert, update, nochange, delete, skip-delete, and re-appear. row_hash
is computed in SQL, and each company runs in its own transaction so the target
and status commit together.

POC limitation: it reads the source live with no staging snapshot, so testing
update/delete means editing the source by hand between runs.

Run: py src/scan_load.py --cycle 2027-01 [--cutoff <iso>] [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
from config_store import ConfigStore  # noqa: E402
from error_text import safe_error  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS = f"[{_SCHEMA}].[approval_status]"
_TARGET = "[dbo].[hr_position_target]"
_SCAN_LOG = f"[{_SCHEMA}].[scan_load_log]"

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")
_COL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# เกณฑ์ guard การลบ
_DELETE_PCT = float(os.environ.get("SCAN_DELETE_PCT", "0.20"))
_DELETE_MIN = int(os.environ.get("SCAN_DELETE_MIN", "10"))

# คอลัมน์ข้อมูล (ไม่ใช่ key) ที่เข้า row_hash
_DATA_COLS = ("employee_name", "employee_status", "effective_date")


def _q(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return ".".join(f"[{p}]" for p in name.split("."))


def _hash_expr(alias: str) -> str:
    """SQL expression for row_hash, used on both the source and target side."""
    return (
        "HASHBYTES('SHA2_256', CONCAT("
        f"COALESCE(LTRIM(RTRIM({alias}.employee_name)), N'<NULL>'), N'|', "
        f"COALESCE(LTRIM(RTRIM({alias}.employee_status)), N'<NULL>'), N'|', "
        f"COALESCE(CONVERT(char(8), {alias}.effective_date, 112), N'<NULL>')))"
    )


def _now_ict() -> datetime:
    """Current Thailand time (ICT) as a naive datetime, comparable with responded_at in the DB."""
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


def _cycle_first_day(cycle_id: str) -> str:
    """Cycle '2027-01' becomes '2027-01-01', the valid_from date for the run."""
    if not re.fullmatch(r"\d{4}-\d{2}", cycle_id):
        raise ValueError("cycle_id ต้องเป็นรูปแบบ YYYY-MM")
    return f"{cycle_id}-01"


# -- เลือก request ที่จะโหลด (1 company เอา 1 อัน) ----------------------------

def _list_loadable(conn, cycle_id: str, cutoff: datetime) -> List[Dict[str, Any]]:
    """Pick the latest loadable APPROVED request per company.

    APPROVED, responded before the cutoff, and not yet LOADED. Returns the
    dicts to load and marks the ones it replaces as SUPERSEDED along the way.
    """
    cur = conn.cursor()
    cur.execute(
        f"SELECT cycle_id, request_id, source_key, routing_value, source_system, "
        f"responded_at, load_status "
        f"FROM {_STATUS} WHERE cycle_id = ? AND status = 'APPROVED' "
        f"AND responded_at IS NOT NULL AND responded_at < ?",
        cycle_id, cutoff,
    )
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    # จัดกลุ่มต่อ company แล้วเลือกอันที่ตอบล่าสุด
    best: Dict[tuple, Dict[str, Any]] = {}
    superseded: List[Dict[str, Any]] = []
    for r in rows:
        if r.get("load_status") == "LOADED":
            continue  # โหลดแล้วข้าม
        key = (r["source_key"], r["routing_value"])
        cur_best = best.get(key)
        if cur_best is None or r["responded_at"] > cur_best["responded_at"]:
            if cur_best is not None:
                superseded.append(cur_best)
            best[key] = r
        else:
            superseded.append(r)

    for s in superseded:
        _set_load_status(conn, s["cycle_id"], s["request_id"], "SUPERSEDED", commit=True)

    return list(best.values())


def _set_load_status(conn, cycle_id, request_id, load_status, commit=False) -> None:
    cur = conn.cursor()
    cur.execute(
        f"UPDATE {_STATUS} SET load_status = ?, "
        f"loaded_at = CASE WHEN ? = 'LOADED' THEN DATEADD(HOUR, 7, SYSUTCDATETIME()) ELSE loaded_at END, "
        f"updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE cycle_id = ? AND request_id = ?",
        load_status, load_status, cycle_id, request_id,
    )
    if commit:
        conn.commit()


# -- โหลด 1 company ใน transaction เดียว --------------------------------------

def _load_one(conn, item: Dict[str, Any], cycle_id: str, dry_run: bool) -> Dict[str, Any]:
    # เวลาเริ่มของ company นี้ ใช้ลง scan_load_log
    started_at = _now_ict()
    company = item.get("routing_value")
    request_id = item["request_id"]
    batch_key = None

    def _base(result: str, **extra) -> Dict[str, Any]:
        """Build the standard result dict with every field the scan log needs."""
        d = {
            "request_id": request_id, "company": company, "result": result,
            "batch_key": batch_key, "started_at": started_at,
            "src": 0, "active_before": 0,
            "inserted": 0, "updated": 0, "deleted": 0, "nochange": 0,
        }
        d.update(extra)
        return d

    cfg = ConfigStore(conn, _SCHEMA)
    src = cfg.get_source(item["source_key"])
    if src is None:
        return _base("NO_CONFIG")

    source_table = _q(src["source_table"])
    routing_col = src["routing_col"]
    id_col = src["id_col"]
    if not (_COL.fullmatch(routing_col) and _COL.fullmatch(id_col)):
        return _base("BAD_CONFIG")

    batch_key = f"{cycle_id}:{request_id}:{company}"
    valid_from = _cycle_first_day(cycle_id)

    cur = conn.cursor()

    # guard: source ว่างเปล่า
    cur.execute(f"SELECT COUNT(*) FROM {source_table} WHERE [{routing_col}] = ?", company)
    src_count = cur.fetchone()[0]
    if src_count == 0:
        _set_load_status(conn, cycle_id, request_id, "SKIPPED_EMPTY_SOURCE", commit=True)
        return _base("SKIPPED_EMPTY_SOURCE", src=0)

    # guard: key ซ้ำใน source
    cur.execute(
        f"SELECT COUNT(*) FROM (SELECT [{id_col}] FROM {source_table} "
        f"WHERE [{routing_col}] = ? GROUP BY [{id_col}] HAVING COUNT(*) > 1) d",
        company,
    )
    if cur.fetchone()[0] > 0:
        _set_load_status(conn, cycle_id, request_id, "FAILED", commit=True)
        return _base("FAILED_DUPLICATE_KEY", src=src_count)

    # นับ active ปัจจุบัน และจำนวนที่จะลบ
    cur.execute(
        f"SELECT COUNT(*) FROM {_TARGET} WHERE company_code = ? AND is_active = 1 "
        f"AND row_state = 'ACTIVE'", company,
    )
    active_count = cur.fetchone()[0]
    cur.execute(
        f"SELECT COUNT(*) FROM {_TARGET} t WHERE t.company_code = ? AND t.is_active = 1 "
        f"AND t.row_state = 'ACTIVE' AND NOT EXISTS (SELECT 1 FROM {source_table} s "
        f"WHERE s.[{routing_col}] COLLATE DATABASE_DEFAULT = t.company_code COLLATE DATABASE_DEFAULT "
        f"AND s.[{id_col}] COLLATE DATABASE_DEFAULT = t.position_id COLLATE DATABASE_DEFAULT)",
        company,
    )
    delete_count = cur.fetchone()[0]

    # guard: ลบเกินเกณฑ์ ยกเว้นรอบโหลดแรก
    if active_count > 0 and delete_count > _DELETE_MIN and \
            delete_count > _DELETE_PCT * active_count:
        _set_load_status(conn, cycle_id, request_id, "FAILED", commit=True)
        return _base("FAILED_DELETE_THRESHOLD", src=src_count,
                     active_before=active_count, deleted=delete_count)

    if dry_run:
        return _base("DRY_RUN", src=src_count, active_before=active_count,
                     deleted=delete_count)

    # ---- 1 transaction ต่อ 1 company ----
    try:
        src_h = _hash_expr("s")
        # UPDATE + RE-APPEAR: key ยัง active แต่ hash ต่างหรือเคยถูกลบ ปิดแถวเก่า
        cur.execute(
            f"""
            UPDATE t SET is_active = 0, valid_to = ?
            FROM {_TARGET} t
            INNER JOIN {source_table} s
              ON s.[{routing_col}] COLLATE DATABASE_DEFAULT = t.company_code COLLATE DATABASE_DEFAULT
             AND s.[{id_col}] COLLATE DATABASE_DEFAULT = t.position_id COLLATE DATABASE_DEFAULT
            WHERE t.company_code = ? AND t.is_active = 1
              AND (t.row_state = 'DELETED' OR t.row_hash <> {src_h})
            """,
            valid_from, company,
        )
        # แถวที่เพิ่งปิดไปนับเป็นจำนวน update/reappear
        updated_count = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
        # INSERT แถว ACTIVE ใหม่: key ใน source ที่ยังไม่มีแถว active
        cur.execute(
            f"""
            INSERT INTO {_TARGET}
              (company_code, position_id, employee_name, employee_status, effective_date,
               row_hash, valid_from, valid_to, is_active, row_state,
               cycle_id, request_id, load_batch_key, loaded_at)
            SELECT s.[{routing_col}], s.[{id_col}], s.employee_name, s.employee_status,
                   s.effective_date, {src_h}, ?, NULL, 1, 'ACTIVE',
                   ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME())
            FROM {source_table} s
            WHERE s.[{routing_col}] = ?
              AND NOT EXISTS (SELECT 1 FROM {_TARGET} t
                  WHERE t.company_code COLLATE DATABASE_DEFAULT = s.[{routing_col}] COLLATE DATABASE_DEFAULT
                    AND t.position_id COLLATE DATABASE_DEFAULT = s.[{id_col}] COLLATE DATABASE_DEFAULT
                    AND t.is_active = 1)
            """,
            valid_from, cycle_id, request_id, batch_key, company,
        )
        # จำนวนแถว active ที่เขียนใหม่รอบนี้ นับเป็น inserted
        inserted_count = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
        # DELETE: แถว active ที่หายจาก source ปิดแถวเก่าแล้วใส่แถว DELETED แทน
        #    ใช้ table variable @td ใน execute เดียว
        cur.execute(
            f"""
            DECLARE @td TABLE (
                position_id NVARCHAR(64), employee_name NVARCHAR(256),
                employee_status NVARCHAR(64), effective_date DATE, row_hash VARBINARY(32));

            UPDATE t SET is_active = 0, valid_to = ?
            OUTPUT deleted.position_id, deleted.employee_name, deleted.employee_status,
                   deleted.effective_date, deleted.row_hash INTO @td
            FROM {_TARGET} t
            WHERE t.company_code = ? AND t.is_active = 1 AND t.row_state = 'ACTIVE'
              AND NOT EXISTS (SELECT 1 FROM {source_table} s
                  WHERE s.[{routing_col}] COLLATE DATABASE_DEFAULT = t.company_code COLLATE DATABASE_DEFAULT
                    AND s.[{id_col}] COLLATE DATABASE_DEFAULT = t.position_id COLLATE DATABASE_DEFAULT);

            INSERT INTO {_TARGET}
              (company_code, position_id, employee_name, employee_status, effective_date,
               row_hash, valid_from, valid_to, is_active, row_state,
               cycle_id, request_id, load_batch_key, loaded_at, deleted_at)
            SELECT ?, d.position_id, d.employee_name, d.employee_status, d.effective_date,
                   d.row_hash, ?, NULL, 1, 'DELETED',
                   ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), DATEADD(HOUR, 7, SYSUTCDATETIME())
            FROM @td d;
            """,
            valid_from, company, company, valid_from, cycle_id, request_id, batch_key,
        )

        # อัปเดต status ใน transaction เดียวกัน
        cur.execute(
            f"UPDATE {_STATUS} SET load_status = 'LOADED', "
            f"loaded_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), "
            f"updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE cycle_id = ? AND request_id = ?",
            cycle_id, request_id,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # nochange = source ที่ไม่ได้ถูกแตะรอบนี้
    nochange_count = max(src_count - inserted_count, 0)
    return _base("LOADED", src=src_count, active_before=active_count,
                 inserted=inserted_count, updated=updated_count,
                 deleted=delete_count, nochange=nochange_count)


def _write_scan_log(conn, *, run_id: str, cycle_id: str, dry_run: bool,
                    res: Dict[str, Any]) -> None:
    """Write one scan_load_log row per processed company for audit."""
    cur = conn.cursor()
    cur.execute(
        f"INSERT INTO {_SCAN_LOG} "
        "(run_id, cycle_id, request_id, company_code, result, "
        " source_count, active_before, inserted_count, updated_count, deleted_count, "
        " nochange_count, dry_run, error_message, started_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        run_id, cycle_id, res.get("request_id"),
        res.get("company"), res.get("result"),
        int(res.get("src") or 0), int(res.get("active_before") or 0),
        int(res.get("inserted") or 0), int(res.get("updated") or 0),
        int(res.get("deleted") or 0), int(res.get("nochange") or 0),
        (1 if dry_run else 0), (res.get("error") or None),
        res.get("started_at") or _now_ict(),
    )
    conn.commit()


def scan_load(cycle_id: str, cutoff: Optional[datetime] = None,
              dry_run: bool = False) -> Dict[str, Any]:
    conn = connect()
    run_id = str(uuid.uuid4())  # ผูกทุก company ในรอบ scan เดียวกัน
    try:
        if cutoff is None:
            # ใช้ now เป็น cutoff เอาทุก APPROVED ที่กดมาแล้ว
            cutoff = _now_ict()
        loadable = _list_loadable(conn, cycle_id, cutoff)
        results: List[Dict[str, Any]] = []
        for it in loadable:
            try:
                res = _load_one(conn, it, cycle_id, dry_run)
            except Exception as exc:  # load ล่ม log ไว้แล้วไป company ถัดไป
                res = {
                    "request_id": it.get("request_id"), "company": it.get("routing_value"),
                    "result": "FAILED_EXCEPTION", "batch_key": None,
                    "started_at": _now_ict(), "src": 0, "active_before": 0,
                    "inserted": 0, "updated": 0, "deleted": 0, "nochange": 0,
                    "error": safe_error(exc),
                }
            # เขียน audit log ทุก company ไม่ว่าผลเป็นอะไร
            try:
                _write_scan_log(conn, run_id=run_id, cycle_id=cycle_id,
                                dry_run=dry_run, res=res)
            except Exception as log_exc:  # log ล้มไม่ควรทำให้ scan ทั้งรอบพัง
                print(f"[WARN] เขียน scan_load_log ไม่สำเร็จ: {type(log_exc).__name__}",
                      file=sys.stderr)
            results.append(res)
        return {"status": "DONE", "cycle_id": cycle_id, "dry_run": dry_run,
                "run_id": run_id, "cutoff": cutoff.isoformat(),
                "count": len(results), "results": results}
    finally:
        conn.close()


def main() -> int:
    import json
    ap = argparse.ArgumentParser(description="Scan วันที่ 1 โหลด APPROVED เข้า target")
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2027-01")
    ap.add_argument("--cutoff", default=None, help="ISO-8601 พร้อม offset เช่น 2027-01-01T00:00:00+07:00 หรือ ...Z (ว่าง = ตอนนี้ เวลาไทย)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cutoff = None
    if a.cutoff:
        # cutoff เทียบกับ responded_at ใน DB ซึ่งเป็นเวลาไทย -> แปลงเป็น ICT ให้ตรงกัน
        cutoff = datetime.fromisoformat(a.cutoff.replace("Z", "+00:00")).astimezone(
            timezone(timedelta(hours=7))).replace(tzinfo=None)
    r = scan_load(a.cycle, cutoff, a.dry_run)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
