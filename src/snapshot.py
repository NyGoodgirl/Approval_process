"""Monthly snapshot of the target table into read-only NON_SAP_<yyyyMM>.

Freezes the active rows at the end of a cycle so we can look back at the data
later. Guards completeness first, then does an atomic table swap in phases.
exit code: 0 OK/SKIPPED, 2 BLOCKED by guard, 1 FAILED.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_schema(name: str, env_var: str) -> str:
    # ชื่อ schema ถูกเอาไปต่อ SQL ตรงๆ เลยต้องเช็กว่าเป็น identifier ที่ปลอดภัย
    if not _IDENT_RE.fullmatch(name or ""):
        raise SystemExit(f"{env_var} ไม่ใช่ชื่อ schema ที่ปลอดภัย: {name!r}")
    return name


_SCHEMA = _safe_schema(os.environ.get("AZURE_SQL_SCHEMA", "approval"), "AZURE_SQL_SCHEMA")
_SNAP_SCHEMA = _safe_schema(os.environ.get("SNAPSHOT_SCHEMA", "dbo"), "SNAPSHOT_SCHEMA")  # prod ใช้ 'snapshot'
_STATUS = f"[{_SCHEMA}].[approval_status]"
_RULE = f"[{_SCHEMA}].[routing_rule]"
_SCAN_LOG = f"[{_SCHEMA}].[scan_load_log]"
_TARGET = "[dbo].[hr_position_target]"
_SOURCE_SYSTEM = "NON_SAP"

_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

_EXIT_OK, _EXIT_BLOCKED, _EXIT_FAILED = 0, 2, 1


def _nowict() -> datetime:
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


def _yyyymm(cycle: str) -> str:
    return cycle.replace("-", "")  # 2026-10 เป็น 202610


def _snap_name(cycle: str) -> str:
    return f"NON_SAP_{_yyyymm(cycle)}"


# -- GUARD -------------------------------------------------------------------

def _expected_companies(cur) -> List[str]:
    """Companies we expect: distinct active routing_value for NON_SAP sources."""
    cur.execute(
        f"SELECT DISTINCT r.routing_value FROM {_RULE} r "
        f"INNER JOIN [{_SCHEMA}].[source_registry] s "
        f"  ON s.source_key = r.source_key "
        f"WHERE r.active = 1 AND s.active = 1 AND s.source_system = ?",
        _SOURCE_SYSTEM,
    )
    return [r[0] for r in cur.fetchall()]


def _latest_scan_result(cur, cycle: str, company: str) -> Optional[str]:
    """Latest scan result for this company in the cycle, or None if never scanned."""
    cur.execute(
        f"SELECT TOP 1 result FROM {_SCAN_LOG} "
        f"WHERE cycle_id = ? AND company_code = ? "
        f"AND result NOT LIKE 'SNAPSHOT%' AND result <> 'SUPERSEDED' AND dry_run = 0 "
        f"ORDER BY log_id DESC",
        cycle, company,
    )
    row = cur.fetchone()
    return row[0] if row else None


def _baseline_result(cur, cycle: str, company: str) -> Optional[str]:
    """Latest data-bearing result from earlier cycles, or None if there is none."""
    cur.execute(
        f"SELECT TOP 1 result FROM {_SCAN_LOG} "
        f"WHERE company_code = ? AND cycle_id < ? "
        f"AND result IN ('LOADED','SKIPPED_EMPTY_SOURCE') AND dry_run = 0 "
        f"ORDER BY cycle_id DESC, log_id DESC",
        company, cycle,
    )
    row = cur.fetchone()
    return row[0] if row else None


def _has_approved(cur, cycle: str, company: str) -> bool:
    """Whether this company has an APPROVED request in the cycle."""
    cur.execute(
        f"SELECT COUNT(*) FROM {_STATUS} WHERE cycle_id = ? AND routing_value = ? "
        f"AND status = 'APPROVED'",
        cycle, company,
    )
    return cur.fetchone()[0] > 0


def run_guard(cur, cycle: str) -> Dict[str, Any]:
    """Check completeness. Returns ok plus the A/B/C alert groups and blocking list."""
    expected = _expected_companies(cur)
    group_a: List[str] = []           # ไม่มี APPROVED
    group_b: List[Tuple[str, str]] = []  # โหลดไม่สำเร็จ หรือ approved แล้วแต่ยังไม่ scan
    group_c: List[str] = []           # เคยมีข้อมูลแต่รอบนี้ว่าง

    for comp in expected:
        latest = _latest_scan_result(cur, cycle, comp)
        if latest == "LOADED":
            continue  # ครบ
        if latest == "SKIPPED_EMPTY_SOURCE":
            base = _baseline_result(cur, cycle, comp)
            if base == "LOADED":
                group_c.append(comp)           # เพิ่งเปลี่ยนจากมีข้อมูลเป็นว่าง ต้องยืนยัน
            # เคยว่างอยู่แล้ว ถือว่าบริษัทปิด ผ่านได้
            continue
        if latest in ("NO_CONFIG", "BAD_CONFIG") or (latest and latest.startswith("FAILED")):
            group_b.append((comp, latest))
            continue
        # ไม่มีผล scan เลย แยกด้วย APPROVED
        if _has_approved(cur, cycle, comp):
            group_b.append((comp, "APPROVED_NOT_SCANNED"))
        else:
            group_a.append(comp)

    blocking = list(group_a) + [c for c, _ in group_b] + list(group_c)
    return {"ok": len(blocking) == 0, "blocking": blocking,
            "group_a": group_a, "group_b": group_b, "group_c": group_c}


def _format_alert(g: Dict[str, Any]) -> str:
    lines = []
    if g["group_a"]:
        lines.append(f"  [A] ไม่มี APPROVED ในรอบ (ตามคนส่งไฟล์/อนุมัติ): {', '.join(g['group_a'])}")
    if g["group_b"]:
        items = ", ".join(f"{c}({r})" for c, r in g["group_b"])
        lines.append(f"  [B] ยังไม่โหลดสำเร็จ (รัน scan_load / NO_CONFIG,BAD_CONFIG=แก้ config): {items}")
    if g["group_c"]:
        lines.append(f"  [C] เคย LOADED แต่รอบนี้ source ว่าง — ยืนยันบริษัทปิดด้วย --force: {', '.join(g['group_c'])}")
    return "\n".join(lines) if lines else "  (ครบทุก company)"


# -- SNAPSHOT core -----------------------------------------------------------

def _table_exists(cur, schema: str, name: str) -> bool:
    cur.execute("SELECT OBJECT_ID(?)", f"[{schema}].[{name}]")
    return cur.fetchone()[0] is not None


def _write_log(conn_cur, *, cycle: str, result: str, row_count: int = 0,
               active_count: int = 0, forced: bool = False, error: str = "",
               blocking: Optional[List[str]] = None) -> None:
    """Write one SNAPSHOT* row to scan_load_log for this cycle."""
    msg_parts = []
    if forced:
        msg_parts.append("FORCED")
    if blocking:
        msg_parts.append("blocked_companies=" + ",".join(blocking))
    if active_count and row_count != active_count:
        msg_parts.append(f"count_mismatch target_active={active_count} snapshot={row_count}")
    if error:
        msg_parts.append(error)
    conn_cur.execute(
        f"INSERT INTO {_SCAN_LOG} "
        "(run_id, cycle_id, request_id, company_code, result, "
        " source_count, active_before, inserted_count, updated_count, deleted_count, "
        " nochange_count, dry_run, error_message, started_at, finished_at) "
        "VALUES (?, ?, ?, NULL, ?, NULL, ?, ?, 0, 0, 0, 0, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        f"snapshot:{cycle}", cycle, _snap_name(cycle), result,
        int(active_count), int(row_count),
        (" | ".join(msg_parts) or None), _nowict(),
    )


def snapshot(cycle: str, *, overwrite: bool = False, force: bool = False) -> Dict[str, Any]:
    """Build the snapshot for a cycle. Returns result and exit_code."""
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็นรูปแบบ YYYY-MM (01-12) เช่น 2026-10")

    name = _snap_name(cycle)
    tmp = f"{name}__tmp"
    full = f"[{_SNAP_SCHEMA}].[{name}]"
    full_tmp = f"[{_SNAP_SCHEMA}].[{tmp}]"
    lock_name = f"NON_SAP_SNAPSHOT_{_yyyymm(cycle)}"

    conn = connect()
    conn.autocommit = True  # คุม transaction เองทีละเฟส
    cur = conn.cursor()
    got_lock = False
    try:
        # ถือ applock แบบ session กันรันซ้อนตัวเอง ถ้าขอไม่ได้ก็ข้ามไป
        try:
            lc = conn.cursor()
            lc.execute(
                "SET NOCOUNT ON; DECLARE @rc int; "
                "EXEC @rc = sp_getapplock @Resource=?, @LockMode='Exclusive', "
                "@LockOwner='Session', @LockTimeout=5000; SELECT @rc AS rc", lock_name)
            row = lc.fetchone()
            rc = int(row[0]) if row else -999
            lc.close()
            if rc < 0:
                print(f"[SNAPSHOT] ขอ applock ไม่ได้ (rc={rc}) — อาจมี snapshot cycle นี้รันอยู่",
                      file=sys.stderr)
                return {"result": "SNAPSHOT_FAILED", "exit_code": _EXIT_FAILED, "reason": "applock"}
            got_lock = True
        except Exception as e:  # ขอ lock ไม่ได้ก็ไปต่อ
            print(f"[SNAPSHOT] applock ข้าม ({type(e).__name__}) — ใช้ skip-check+swap เป็น safety",
                  file=sys.stderr)

        # skip ถ้าตารางมีอยู่แล้วและไม่ได้สั่ง overwrite
        if _table_exists(cur, _SNAP_SCHEMA, name) and not overwrite:
            _write_log(cur, cycle=cycle, result="SNAPSHOT_SKIPPED")
            print(f"[SNAPSHOT] {name} มีอยู่แล้ว — skip (ใช้ --overwrite เพื่อทับ)")
            return {"result": "SNAPSHOT_SKIPPED", "exit_code": _EXIT_OK, "table": name}

        # ตรวจความครบก่อน
        g = run_guard(cur, cycle)
        if not g["ok"] and not force:
            _write_log(cur, cycle=cycle, result="SNAPSHOT_BLOCKED", blocking=g["blocking"])
            print(f"[SNAPSHOT] BLOCKED — ข้อมูล cycle {cycle} ยังไม่ครบ:")
            print(_format_alert(g))
            print("  (ยืนยันข้าม guard ด้วย --force ถ้าแน่ใจ)")
            return {"result": "SNAPSHOT_BLOCKED", "exit_code": _EXIT_BLOCKED, "guard": g}

        # เฟส 0: สร้างตาราง __tmp
        cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
        # ตั้ง key เป็น NOT NULL กัน ADD PK พัง
        cur.execute(
            f"CREATE TABLE {full_tmp} ("
            " company_code NVARCHAR(64) COLLATE Latin1_General_100_CS_AS NOT NULL,"
            " position_id NVARCHAR(64) COLLATE Latin1_General_100_CS_AS NOT NULL,"
            " employee_name NVARCHAR(256) NULL,"
            " employee_status NVARCHAR(64) NULL,"
            " effective_date DATE NULL,"
            " row_hash VARBINARY(32) NULL,"
            " valid_from DATE NULL, valid_to DATE NULL,"
            " is_active BIT NOT NULL, row_state NVARCHAR(16) NOT NULL,"
            " cycle_id NVARCHAR(64) NULL, request_id NVARCHAR(128) NULL,"
            " load_batch_key NVARCHAR(256) NULL, deleted_at DATETIME2(3) NULL,"
            " source_system NVARCHAR(16) NOT NULL,"
            " snapshot_cycle NVARCHAR(16) NOT NULL,"
            " snapshot_taken_at DATETIME2(3) NOT NULL)"
        )

        # เฟส 1: COUNT + INSERT ใต้ snapshot isolation ให้เห็นข้อมูลจุดเวลาเดียว
        # ถ้า DB ไม่รองรับก็ถอยไป READ COMMITTED
        taken_at = _nowict()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
        except Exception:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        conn.autocommit = False
        try:
            cur.execute(
                f"SELECT COUNT(*) FROM {_TARGET} WHERE is_active = 1")
            active_count = cur.fetchone()[0]
            cur.execute(
                f"INSERT INTO {full_tmp} "
                "(company_code, position_id, employee_name, employee_status, effective_date,"
                " row_hash, valid_from, valid_to, is_active, row_state, cycle_id, request_id,"
                " load_batch_key, deleted_at, source_system, snapshot_cycle, snapshot_taken_at) "
                f"SELECT company_code, position_id, employee_name, employee_status, effective_date,"
                " row_hash, valid_from, valid_to, is_active, row_state, cycle_id, request_id,"
                " load_batch_key, deleted_at, ?, ?, ? "
                f"FROM {_TARGET} WHERE is_active = 1",
                _SOURCE_SYSTEM, cycle, taken_at,
            )
            row_count = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
            conn.commit()
        except Exception:
            conn.rollback()
            conn.autocommit = True
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
            raise
        conn.autocommit = True
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")

        # เฟส 2: ADD PK ถ้าล้มแปลว่า target มี active ซ้ำ key ต้องไปสืบ
        try:
            cur.execute(
                f"ALTER TABLE {full_tmp} ADD CONSTRAINT [PK_{name}__tmp] "
                "PRIMARY KEY (company_code, position_id)")
        except Exception as e:
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
            _write_log(cur, cycle=cycle, result="SNAPSHOT_FAILED",
                       error=f"PK failed (target อาจมี active ซ้ำ key): {type(e).__name__}")
            print(f"[SNAPSHOT] FAILED — ADD PK ล้ม: {type(e).__name__} "
                  f"(ตรวจ active ซ้ำ key ใน target)", file=sys.stderr)
            return {"result": "SNAPSHOT_FAILED", "exit_code": _EXIT_FAILED}

        # เฟส 3: สลับตารางและเขียน log
        conn.autocommit = False
        try:
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full}", full)
            # เปลี่ยนชื่อตาราง __tmp เป็นชื่อจริง
            cur.execute("EXEC sp_rename ?, ?", f"{_SNAP_SCHEMA}.{tmp}", name)
            # เปลี่ยนชื่อ constraint PK ให้ตรงกับตารางใหม่
            cur.execute("EXEC sp_rename ?, ?, 'OBJECT'",
                        f"{_SNAP_SCHEMA}.PK_{name}__tmp", f"PK_{name}")
            _write_log(cur, cycle=cycle, result="SNAPSHOT",
                       row_count=row_count, active_count=active_count, forced=(not g["ok"]),
                       blocking=(g["blocking"] if not g["ok"] else None))
            conn.commit()
        except Exception:
            conn.rollback()
            conn.autocommit = True
            raise
        conn.autocommit = True

        warn = ""
        if row_count != active_count:
            warn = f" [WARN count mismatch: target_active={active_count}, snapshot={row_count}]"
        forced_note = " (FORCED)" if not g["ok"] else ""
        print(f"[SNAPSHOT] OK -> {_SNAP_SCHEMA}.{name} : {row_count} แถว{forced_note}{warn}")
        if not g["ok"]:
            print("  ข้าม guard ด้วย --force:")
            print(_format_alert(g))
        return {"result": "SNAPSHOT", "exit_code": _EXIT_OK, "table": name,
                "row_count": row_count, "active_count": active_count,
                "forced": (not g["ok"])}
    finally:
        if got_lock:
            try:
                conn.autocommit = True
                rc2 = conn.cursor()
                rc2.execute("EXEC sp_releaseapplock @Resource=?, @LockOwner='Session'", lock_name)
                rc2.close()
            except Exception:
                pass
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Monthly snapshot NON_SAP_<yyyyMM>")
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2026-10")
    ap.add_argument("--overwrite", action="store_true",
                    help="ทับตาราง snapshot ที่มีอยู่แล้ว (default = skip)")
    ap.add_argument("--force", action="store_true",
                    help="ข้าม guard ความครบ (ยืนยันโดยคน) — บันทึก forced ใน log")
    a = ap.parse_args()
    r = snapshot(a.cycle, overwrite=a.overwrite, force=a.force)
    import json
    print(json.dumps({k: v for k, v in r.items() if k != "guard"},
                     ensure_ascii=False, default=str))
    return int(r.get("exit_code", _EXIT_FAILED))


if __name__ == "__main__":
    raise SystemExit(main())
