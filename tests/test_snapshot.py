"""ทดสอบ snapshot.py — สร้าง NON_SAP_<yyyyMM> จาก target (guard + 4 เฟส + log).

ครอบคลุม:
  1. snapshot_active_only : snapshot เก็บเฉพาะ is_active=1 (ไม่เอาเวอร์ชันเก่า is_active=0)
  2. skip_if_exists       : รันซ้ำไม่มี --overwrite -> SNAPSHOT_SKIPPED (ตารางไม่เปลี่ยน)
  3. overwrite_ok         : --overwrite -> ทับได้ (atomic swap)
  4. guard_block          : company ควรมาแต่ยังไม่ LOADED -> SNAPSHOT_BLOCKED (exit 2)
  5. force_skips_guard    : --force -> ผ่าน + log forced
  6. tmp_leftover_ok      : มี __tmp ค้าง -> รันได้ (DROP ก่อน)
  7. log_result           : log scan_load_log มี result SNAPSHOT* ถูกต้อง
  8. source_system_const  : ทุกแถว snapshot มี source_system='NON_SAP'

ใช้ company SNAP1/SNAP2 + source_key SNAP_SRC + cycle 2099-NN (เดือน 01-12) — cleanup ท้ายสุด.
รัน: py tests/test_snapshot.py
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import now_ict_naive  # noqa: E402

from _db import connect  # noqa: E402
import scan_load  # noqa: E402
import snapshot as snap  # noqa: E402

C1, C2 = "SNAP1", "SNAP2"
SRC_KEY = "SNAP_SRC"
_PASS, _FAIL = [], []


_RESULT_FILE = Path(__file__).resolve().parent.parent / "_snapresult.txt"
_LOG_LINES = []
def _log(s):
    _LOG_LINES.append(s); print(s)
    try:
        _RESULT_FILE.write_text("\n".join(_LOG_LINES), encoding="utf-8")
    except Exception:
        pass
def _ok(n): _PASS.append(n); _log(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); _log(f"  FAIL {n} {d}")
def _check(n, c, d=""): _ok(n) if c else _fail(n, d)


def _drop_snap(cur, cycle):
    name = snap._snap_name(cycle)
    cur.execute(f"IF OBJECT_ID('[dbo].[{name}]') IS NOT NULL DROP TABLE [dbo].[{name}]")
    cur.execute(f"IF OBJECT_ID('[dbo].[{name}__tmp]') IS NOT NULL DROP TABLE [dbo].[{name}__tmp]")


def _cleanup(conn):
    cur = conn.cursor()
    for mm in range(1, 13):
        _drop_snap(cur, f"2099-{mm:02d}")
    cur.execute("DELETE FROM approval.scan_load_log WHERE company_code IN (?, ?) OR cycle_id LIKE '2099-%'", C1, C2)
    cur.execute("DELETE FROM dbo.hr_position_target WHERE company_code IN (?, ?)", C1, C2)
    cur.execute("DELETE FROM dbo.hr_position WHERE company_code IN (?, ?)", C1, C2)
    cur.execute("DELETE FROM approval.approval_status WHERE request_id LIKE 'zzsnap%'")
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ?", SRC_KEY)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", SRC_KEY)
    conn.commit()


_DEACTIVATED = []  # (source_key, routing_value) ที่เทสต์ปิดชั่วคราว -> เปิดคืนตอนจบ


def _setup_config(conn, companies):
    cur = conn.cursor()
    # บันทึก + ปิด routing_rule NON_SAP อื่น ๆ ที่ active อยู่ (เช่น HR_POSITION/1000 ของจริง)
    # ชั่วคราว เพื่อให้ expected set ของ guard = เฉพาะ company ของเทสต์ (deterministic)
    cur.execute(
        "SELECT r.source_key, r.routing_value FROM approval.routing_rule r "
        "INNER JOIN approval.source_registry s ON s.source_key = r.source_key "
        "WHERE r.active = 1 AND s.source_system = 'NON_SAP' AND r.source_key <> ?",
        SRC_KEY)
    for sk, rv in cur.fetchall():
        _DEACTIVATED.append((sk, rv))
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 0 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    cur.execute(
        "INSERT INTO approval.source_registry "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, active, status_col) "
        "VALUES (?, 'NON_SAP', 'dbo.hr_position', 'company_code', 'position_id', 'HR', 1, 'employee_status')",
        SRC_KEY)
    for c in companies:
        cur.execute(
            "INSERT INTO approval.routing_rule "
            "(source_key, routing_value, approver_upn, target_table, active) "
            "VALUES (?, ?, 'a@x.com', 'dbo.hr_position_target', 1)", SRC_KEY, c)
    conn.commit()


def _restore_config(conn):
    """เปิด routing_rule ที่เทสต์ปิดชั่วคราวตอน setup กลับคืน (เฉพาะที่ปิดเอง)."""
    cur = conn.cursor()
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 1 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    _DEACTIVATED.clear()


def _src_set(conn, comp, rows):
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.hr_position WHERE company_code = ?", comp)
    for pid, name, status in rows:
        cur.execute(
            "INSERT INTO dbo.hr_position "
            "(position_id, employee_name, company_code, employee_status, effective_date) "
            "VALUES (?, ?, ?, ?, '2099-01-01')", pid, name, comp, status)
    conn.commit()


def _approve_scan(conn, cycle, req, comp):
    """approve + scan company หนึ่งให้ LOADED ใน cycle."""
    cur = conn.cursor()
    resp = now_ict_naive() - timedelta(days=1)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, req, SRC_KEY, comp, resp)
    conn.commit()
    scan_load.scan_load(cycle)


def _snap_rows(conn, cycle):
    name = snap._snap_name(cycle)
    cur = conn.cursor()
    cur.execute(f"SELECT company_code, position_id, is_active, row_state, source_system "
                f"FROM [dbo].[{name}] ORDER BY company_code, position_id")
    return cur.fetchall()


def _last_log(conn, cycle):
    cur = conn.cursor()
    cur.execute("SELECT TOP 1 result, error_message FROM approval.scan_load_log "
                "WHERE cycle_id = ? AND result LIKE 'SNAPSHOT%' ORDER BY log_id DESC", cycle)
    r = cur.fetchone()
    return (r[0], r[1]) if r else (None, None)


def _run(conn) -> None:
    # ===== เตรียม: cycle 2099-01 โหลด C1 (3 คน) + C2 (2 คน) ให้ LOADED ครบ =====
    _src_set(conn, C1, [("P1", "A", "Active"), ("P2", "B", "Active"), ("P3", "C", "New Joiner")])
    _src_set(conn, C2, [("Q1", "D", "Active"), ("Q2", "E", "Active")])
    _approve_scan(conn, "2099-01", "zzsnap-c1-01", C1)
    _approve_scan(conn, "2099-01", "zzsnap-c2-01", C2)

    # ===== 1) snapshot active only =====
    r = snap.snapshot("2099-01")
    rows = _snap_rows(conn, "2099-01")
    all_active = all(x[2] == 1 for x in rows)
    _check("snapshot_active_only",
           r["result"] == "SNAPSHOT" and len(rows) == 5 and all_active,
           f"(result={r['result']}, rows={len(rows)}, all_active={all_active})")

    # ===== 8) source_system const =====
    _check("source_system_const", all(x[4] == "NON_SAP" for x in rows),
           f"(systems={set(x[4] for x in rows)})")

    # ===== 7) log result = SNAPSHOT =====
    lr, _ = _last_log(conn, "2099-01")
    _check("log_result", lr == "SNAPSHOT", f"(log result={lr})")

    # ===== 2) skip if exists =====
    r2 = snap.snapshot("2099-01")
    _check("skip_if_exists", r2["result"] == "SNAPSHOT_SKIPPED" and r2["exit_code"] == 0,
           f"(r={r2})")

    # ===== 3) overwrite =====
    r3 = snap.snapshot("2099-01", overwrite=True)
    rows3 = _snap_rows(conn, "2099-01")
    _check("overwrite_ok", r3["result"] == "SNAPSHOT" and len(rows3) == 5, f"(r={r3})")

    # ===== 6) tmp leftover -> ยังรันได้ =====
    cur = conn.cursor()
    cur.execute("IF OBJECT_ID('[dbo].[NON_SAP_209901__tmp]') IS NULL "
                "SELECT * INTO [dbo].[NON_SAP_209901__tmp] FROM [dbo].[NON_SAP_209901] WHERE 1=0")
    conn.commit()
    r6 = snap.snapshot("2099-01", overwrite=True)
    _check("tmp_leftover_ok", r6["result"] == "SNAPSHOT", f"(r={r6})")

    # ===== 4) guard block: cycle 2099-02, C1 LOADED แต่ C2 ยังไม่ scan =====
    _src_set(conn, C1, [("P1", "A", "Active"), ("P2", "B", "Active"), ("P3", "C", "New Joiner")])
    _approve_scan(conn, "2099-02", "zzsnap-c1-02", C1)  # C1 LOADED, C2 ไม่มี scan ใน 2099-02
    r4 = snap.snapshot("2099-02")
    _check("guard_block", r4["result"] == "SNAPSHOT_BLOCKED" and r4["exit_code"] == 2,
           f"(r={r4})")

    # ===== 5) force ข้าม guard =====
    r5 = snap.snapshot("2099-02", force=True)
    lr5, msg5 = _last_log(conn, "2099-02")
    _check("force_skips_guard",
           r5["result"] == "SNAPSHOT" and r5.get("forced") is True
           and lr5 == "SNAPSHOT" and (msg5 or "").find("FORCED") >= 0,
           f"(r={r5}, log={lr5}, msg={msg5})")


def main() -> int:
    conn = connect()
    _cleanup(conn)
    _setup_config(conn, [C1, C2])
    try:
        _run(conn)
    finally:
        _restore_config(conn)   # เปิด routing_rule จริงที่ปิดชั่วคราวกลับคืนเสมอ
        _cleanup(conn)
        conn.close()
    _log(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        tb = traceback.format_exc()
        _LOG_LINES.append("EXCEPTION:\n" + tb)
        _RESULT_FILE.write_text("\n".join(_LOG_LINES), encoding="utf-8")
        raise
    raise SystemExit(rc)
