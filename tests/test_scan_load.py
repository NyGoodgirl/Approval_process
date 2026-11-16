"""Test scan_load กับ Azure SQL จริง — 6 กรณี + guard + idempotent + cross-company.

เทคนิค: POC source ไม่มี cycle_id -> จำลองการเปลี่ยน source ด้วยการ "แก้ dbo.hr_position มือ"
ระหว่างรอบ (insert/update/delete) แล้วรัน scan คนละ cycle. ทุก test เตรียมสถานะเองและ cleanup.

รัน: py tests/test_scan_load.py
ใช้ company 'ZZT1'/'ZZT2' (เฉพาะ test) + request/cycle ขึ้นต้น zz — cleanup ท้ายสุด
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
C1, C2 = "ZZT1", "ZZT2"  # test companies
SRC_KEY = "ZZT_SRC"


def _ok(n): _PASS.append(n); print(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); print(f"  FAIL {n} {d}")
def _check(n, cond, d=""): _ok(n) if cond else _fail(n, d)


def _cleanup(conn):
    cur = conn.cursor()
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
    """ตั้งข้อมูล source ของ company = rows (list ของ (pid, name, status)). ลบเก่าก่อน."""
    cur = conn.cursor()
    cur.execute("DELETE FROM [dbo].[hr_position] WHERE company_code = ?", company)
    for pid, name, status in rows:
        cur.execute(
            "INSERT INTO [dbo].[hr_position] "
            "(position_id, employee_name, company_code, employee_status, effective_date) "
            "VALUES (?, ?, ?, ?, '2027-01-01')",
            pid, name, company, status,
        )
    conn.commit()


def _approve(conn, cycle, request_id, company, responded_offset_min=0):
    """สร้างแถว status = APPROVED พร้อมโหลด (ข้าม flow ส่งการ์ด)."""
    cur = conn.cursor()
    resp = (now_ict_naive() - timedelta(days=1)
            + timedelta(minutes=responded_offset_min))
    cur.execute(
        "INSERT INTO [approval].[approval_status] "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, request_id, SRC_KEY, company, resp,
    )
    conn.commit()


def _active(conn, company):
    """คืน dict position_id -> (employee_status, row_state) ของแถว is_active=1."""
    cur = conn.cursor()
    cur.execute(
        "SELECT position_id, employee_status, row_state FROM [dbo].[hr_position_target] "
        "WHERE company_code = ? AND is_active = 1", company,
    )
    return {r[0]: (r[1], r[2]) for r in cur.fetchall()}


def _count_versions(conn, company, pid):
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) FROM [dbo].[hr_position_target] WHERE company_code = ? AND position_id = ?",
        company, pid,
    )
    return cur.fetchone()[0]


def _load_status(conn, cycle, request_id):
    cur = conn.cursor()
    cur.execute("SELECT load_status FROM [approval].[approval_status] "
                "WHERE cycle_id = ? AND request_id = ?", cycle, request_id)
    r = cur.fetchone()
    return r[0] if r else None


def main() -> int:
    conn = connect()
    _cleanup(conn)
    _setup_config(conn)

    # ===== รอบ 1: INSERT (first load) =====
    _src_set(conn, C1, [("P1", "Alice", "Active"), ("P2", "Bob", "Active"), ("P3", "Cara", "New Joiner")])
    _approve(conn, "2099-01", "zzr-c1-01", C1)
    scan_load.scan_load("2099-01")
    act = _active(conn, C1)
    _check("insert_first_load", set(act.keys()) == {"P1", "P2", "P3"}
           and all(v[1] == "ACTIVE" for v in act.values()), f"({act})")
    _check("insert_load_status", _load_status(conn, "2099-01", "zzr-c1-01") == "LOADED")

    # ===== รอบ 2: UPDATE P1 (Active->Resigned) + NOCHANGE P2,P3 =====
    _src_set(conn, C1, [("P1", "Alice", "Resigned"), ("P2", "Bob", "Active"), ("P3", "Cara", "New Joiner")])
    _approve(conn, "2099-02", "zzr-c1-02", C1)
    scan_load.scan_load("2099-02")
    act = _active(conn, C1)
    _check("update_p1", act.get("P1") == ("Resigned", "ACTIVE"), f"({act.get('P1')})")
    _check("update_keeps_versions", _count_versions(conn, C1, "P1") == 2, "(P1 ควรมี 2 version)")
    _check("nochange_p2_single", _count_versions(conn, C1, "P2") == 1, "(P2 ไม่ควรมี version ใหม่)")

    # ===== รอบ 3: DELETE P2 (หายจาก source) =====
    _src_set(conn, C1, [("P1", "Alice", "Resigned"), ("P3", "Cara", "New Joiner")])
    _approve(conn, "2099-03", "zzr-c1-03", C1)
    scan_load.scan_load("2099-03")
    act = _active(conn, C1)
    _check("delete_p2_marked", act.get("P2") == ("Active", "DELETED"), f"({act.get('P2')})")
    _check("delete_p1_still_active", act.get("P1") == ("Resigned", "ACTIVE"))

    # ===== รอบ 4: SKIP-DELETE (P2 ยังไม่กลับ) — ไม่สร้างแถว DELETED ใหม่ =====
    v_before = _count_versions(conn, C1, "P2")
    _approve(conn, "2099-04", "zzr-c1-04", C1)
    scan_load.scan_load("2099-04")
    _check("skip_delete_no_new_row", _count_versions(conn, C1, "P2") == v_before,
           f"(P2 versions {v_before}->{_count_versions(conn, C1, 'P2')})")

    # ===== รอบ 5: RE-APPEAR P2 กลับมา =====
    _src_set(conn, C1, [("P1", "Alice", "Resigned"), ("P2", "Bob", "Active"), ("P3", "Cara", "New Joiner")])
    _approve(conn, "2099-05", "zzr-c1-05", C1)
    scan_load.scan_load("2099-05")
    act = _active(conn, C1)
    _check("reappear_p2_active", act.get("P2") == ("Active", "ACTIVE"), f"({act.get('P2')})")

    # ===== cross-company: C2 มี P1 (คนละ company) ไม่โดน delete ตอน scan C1 =====
    _src_set(conn, C2, [("P1", "OtherCo", "Active")])
    _approve(conn, "2099-06", "zzr-c2-01", C2)
    scan_load.scan_load("2099-06")
    # รัน C1 รอบใหม่ (source C1 ไม่มี P1 ของ C2) — C2.P1 ต้องไม่โดนแตะ
    actC2 = _active(conn, C2)
    _check("cross_company_isolated", actC2.get("P1") == ("Active", "ACTIVE"),
           f"(C2.P1 = {actC2.get('P1')})")

    # ===== idempotent: รัน cycle เดิมซ้ำ ไม่เพิ่ม version =====
    v_p1 = _count_versions(conn, C1, "P1")
    scan_load.scan_load("2099-05")  # รันซ้ำ (LOADED แล้ว)
    _check("idempotent_rerun", _count_versions(conn, C1, "P1") == v_p1,
           f"(P1 versions {v_p1}->{_count_versions(conn, C1, 'P1')})")

    # ===== guard: source ว่าง -> SKIPPED =====
    _src_set(conn, C1, [])  # ลบ source C1 หมด
    _approve(conn, "2099-07", "zzr-c1-07", C1)
    scan_load.scan_load("2099-07")
    _check("guard_empty_source", _load_status(conn, "2099-07", "zzr-c1-07") == "SKIPPED_EMPTY_SOURCE",
           f"({_load_status(conn, '2099-07', 'zzr-c1-07')})")

    _cleanup(conn)
    conn.close()
    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
