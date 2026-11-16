"""ทดสอบ scan_load_log — ยืนยันว่า scan_load เขียน audit log ทุกรอบ (insert/update/delete/skip).

ครอบคลุม:
  1. log_insert_counts   : first load 3 แถว -> log 1 แถว result=LOADED, inserted=3, deleted=0
  2. log_update_delete   : รอบ 2 แก้ 1 + ลบ 1 -> log result=LOADED, updated>=1, deleted=1, nochange>=1
  3. log_empty_source    : source ว่าง -> log result=SKIPPED_EMPTY_SOURCE
  4. log_run_id_groups   : ทุก company ในรอบเดียวใช้ run_id เดียวกัน

ใช้ company 'ZZL1'/'ZZL2' + request/cycle ขึ้นต้น zz — cleanup ท้ายสุด.
รัน: py tests/test_scan_load_log.py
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

_PASS, _FAIL = [], []
C1, C2 = "ZZL1", "ZZL2"
SRC_KEY = "ZZL_SRC"


def _ok(n): _PASS.append(n); print(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); print(f"  FAIL {n} {d}")
def _check(n, cond, d=""): _ok(n) if cond else _fail(n, d)


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM [approval].[scan_load_log] WHERE cycle_id LIKE 'zz%' "
                "OR request_id LIKE 'zzr%'")
    cur.execute("DELETE FROM [dbo].[hr_position_target] WHERE company_code IN (?, ?)", C1, C2)
    cur.execute("DELETE FROM [dbo].[hr_position] WHERE company_code IN (?, ?)", C1, C2)
    cur.execute("DELETE FROM [approval].[approval_status] WHERE request_id LIKE 'zzr%'")
    cur.execute("DELETE FROM [approval].[routing_rule] WHERE source_key = ?", SRC_KEY)
    cur.execute("DELETE FROM [approval].[source_registry] WHERE source_key = ?", SRC_KEY)
    conn.commit()


def _setup_config(conn):
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO [approval].[source_registry] "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, active, status_col) "
        "VALUES (?, 'NON_SAP', 'dbo.hr_position', 'company_code', 'position_id', 'HR', 1, 'employee_status')",
        SRC_KEY,
    )
    for comp in (C1, C2):
        cur.execute(
            "INSERT INTO [approval].[routing_rule] "
            "(source_key, routing_value, approver_upn, target_table, active) "
            "VALUES (?, ?, 'a@x.com', 'dbo.hr_position_target', 1)",
            SRC_KEY, comp,
        )
    conn.commit()


def _src_set(conn, company, rows):
    cur = conn.cursor()
    cur.execute("DELETE FROM [dbo].[hr_position] WHERE company_code = ?", company)
    for pid, name, status in rows:
        cur.execute(
            "INSERT INTO [dbo].[hr_position] "
            "(position_id, employee_name, company_code, employee_status, effective_date) "
            "VALUES (?, ?, ?, ?, '2099-01-01')",
            pid, name, company, status,
        )
    conn.commit()


def _approve(conn, cycle, request_id, company):
    cur = conn.cursor()
    resp = now_ict_naive() - timedelta(days=1)
    cur.execute(
        "INSERT INTO [approval].[approval_status] "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, request_id, SRC_KEY, company, resp,
    )
    conn.commit()


def _log_rows(conn, cycle, request_id):
    """คืน log ของ (cycle, request) เรียงเวลาล่าสุดก่อน."""
    cur = conn.cursor()
    cur.execute(
        "SELECT run_id, result, source_count, inserted_count, updated_count, "
        "deleted_count, nochange_count, dry_run "
        "FROM [approval].[scan_load_log] WHERE cycle_id = ? AND request_id = ? "
        "ORDER BY log_id DESC", cycle, request_id,
    )
    cols = ("run_id", "result", "source_count", "inserted", "updated",
            "deleted", "nochange", "dry_run")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def main() -> int:
    conn = connect()
    _cleanup(conn)
    _setup_config(conn)

    # ===== 1) first load 3 แถว -> log inserted=3 =====
    _src_set(conn, C1, [("P1", "Alice", "Active"), ("P2", "Bob", "Active"),
                        ("P3", "Cara", "New Joiner")])
    _approve(conn, "2099-01", "zzr-l1-01", C1)
    scan_load.scan_load("2099-01")
    logs1 = _log_rows(conn, "2099-01", "zzr-l1-01")
    _check("log_insert_counts",
           len(logs1) == 1 and logs1[0]["result"] == "LOADED"
           and logs1[0]["inserted"] == 3 and logs1[0]["deleted"] == 0
           and logs1[0]["source_count"] == 3,
           f"(logs={logs1})")

    # ===== 2) รอบ 2: แก้ P1 (Active->Resigned) + ลบ P3 =====
    _src_set(conn, C1, [("P1", "Alice", "Resigned"), ("P2", "Bob", "Active")])
    _approve(conn, "2099-02", "zzr-l1-02", C1)
    scan_load.scan_load("2099-02")
    logs2 = _log_rows(conn, "2099-02", "zzr-l1-02")
    _check("log_update_delete",
           len(logs2) == 1 and logs2[0]["result"] == "LOADED"
           and logs2[0]["updated"] >= 1 and logs2[0]["deleted"] == 1
           and logs2[0]["nochange"] >= 1,
           f"(logs={logs2})")

    # ===== 3) source ว่าง -> SKIPPED_EMPTY_SOURCE =====
    _src_set(conn, C2, [])  # ไม่มีแถว
    _approve(conn, "2099-03", "zzr-l2-03", C2)
    scan_load.scan_load("2099-03")
    logs3 = _log_rows(conn, "2099-03", "zzr-l2-03")
    _check("log_empty_source",
           len(logs3) == 1 and logs3[0]["result"] == "SKIPPED_EMPTY_SOURCE",
           f"(logs={logs3})")

    # ===== 4) run_id เดียวกันทั้งรอบ (2 company ในรอบเดียว) =====
    _src_set(conn, C1, [("P1", "Alice", "Resigned"), ("P2", "Bob", "Active")])
    _src_set(conn, C2, [("Q1", "Dan", "Active")])
    _approve(conn, "2099-04", "zzr-l1-04", C1)
    _approve(conn, "2099-04", "zzr-l2-04", C2)
    res = scan_load.scan_load("2099-04")
    run_id = res["run_id"]
    cur = conn.cursor()
    cur.execute("SELECT COUNT(DISTINCT run_id) FROM [approval].[scan_load_log] "
                "WHERE cycle_id = '2099-04' AND request_id LIKE 'zzr-l%'")
    distinct_runs = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM [approval].[scan_load_log] "
                "WHERE run_id = ? AND cycle_id = '2099-04'", run_id)
    rows_in_run = cur.fetchone()[0]
    _check("log_run_id_groups", distinct_runs == 1 and rows_in_run == 2,
           f"(distinct_runs={distinct_runs}, rows_in_run={rows_in_run})")

    _cleanup(conn)
    conn.close()
    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
