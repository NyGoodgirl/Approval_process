"""DEMO: merge after approve + log — ด้วยข้อมูลจริงบน Azure SQL (company DEMO1).

เล่าเรื่องครบวงจร:
  รอบ 1 (cycle 2099-01): source 3 คน -> approve -> scan -> INSERT 3
  รอบ 2 (cycle 2099-02): แก้ 1 คน (เปลี่ยน status) + ลบ 1 คน -> scan -> UPDATE 1 + DELETE 1
  แล้ว query target + scan_load_log ให้เห็นผลจริง

ใช้ company DEMO1 + source_key DEMO_SRC + cycle 2099-* -> ไม่ชนข้อม/คอนฟิกจริง.
cleanup ท้ายสุด (แต่โชว์ก่อนลบ). เรียกผ่าน run/demo-merge.ps1
"""
import sys
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import now_ict_naive  # noqa: E402
from _db import connect  # noqa: E402
import scan_load  # noqa: E402

COMP = "DEMO1"
SRC_KEY = "DEMO_SRC"


def cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM approval.scan_load_log WHERE company_code = ?", COMP)
    cur.execute("DELETE FROM dbo.hr_position_target WHERE company_code = ?", COMP)
    cur.execute("DELETE FROM dbo.hr_position WHERE company_code = ?", COMP)
    cur.execute("DELETE FROM approval.approval_status WHERE request_id LIKE 'zzdemo%'")
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ?", SRC_KEY)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", SRC_KEY)
    conn.commit()


def setup_config(conn):
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO approval.source_registry "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, active, status_col) "
        "VALUES (?, 'NON_SAP', 'dbo.hr_position', 'company_code', 'position_id', 'HR', 1, 'employee_status')",
        SRC_KEY)
    cur.execute(
        "INSERT INTO approval.routing_rule "
        "(source_key, routing_value, approver_upn, target_table, active) "
        "VALUES (?, ?, 'demo@x.com', 'dbo.hr_position_target', 1)", SRC_KEY, COMP)
    conn.commit()


def src_set(conn, rows):
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.hr_position WHERE company_code = ?", COMP)
    for pid, name, status in rows:
        cur.execute(
            "INSERT INTO dbo.hr_position "
            "(position_id, employee_name, company_code, employee_status, effective_date) "
            "VALUES (?, ?, ?, ?, '2099-01-01')", pid, name, COMP, status)
    conn.commit()


def approve(conn, cycle, req):
    cur = conn.cursor()
    resp = now_ict_naive() - timedelta(days=1)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, req, SRC_KEY, COMP, resp)
    conn.commit()


def show_target(conn, label):
    cur = conn.cursor()
    print(f"\n----- dbo.hr_position_target ({label}) -----")
    cur.execute(
        "SELECT position_id, employee_name, employee_status, is_active, row_state, cycle_id "
        "FROM dbo.hr_position_target WHERE company_code = ? ORDER BY position_id, row_sk", COMP)
    rows = cur.fetchall()
    print(f"  {'pid':<7}{'name':<14}{'status':<12}{'active':<7}{'state':<9}cycle")
    for r in rows:
        print(f"  {str(r[0]):<7}{str(r[1]):<14}{str(r[2]):<12}{str(bool(r[3])):<7}{str(r[4]):<9}{r[5]}")
    print(f"  (รวม {len(rows)} แถว | active={sum(1 for r in rows if r[3])})")


def show_log(conn):
    cur = conn.cursor()
    print("\n----- approval.scan_load_log (DEMO1) -----")
    cur.execute(
        "SELECT cycle_id, result, source_count, inserted_count, updated_count, "
        "deleted_count, nochange_count "
        "FROM approval.scan_load_log WHERE company_code = ? ORDER BY log_id", COMP)
    print(f"  {'cycle':<9}{'result':<9}{'src':<5}{'ins':<5}{'upd':<5}{'del':<5}{'noc':<5}")
    for r in cur.fetchall():
        print(f"  {str(r[0]):<9}{str(r[1]):<9}{str(r[2]):<5}{str(r[3]):<5}{str(r[4]):<5}"
              f"{str(r[5]):<5}{str(r[6]):<5}")


def main():
    conn = connect()
    cleanup(conn)
    setup_config(conn)

    print("=" * 64)
    print("รอบ 1 (cycle 2099-01): source 3 คน -> approve -> scan (คาดหวัง INSERT 3)")
    print("=" * 64)
    src_set(conn, [("P1001", "Somchai A.", "Active"),
                   ("P1002", "Suda B.", "Active"),
                   ("P1003", "Anan C.", "New Joiner")])
    approve(conn, "2099-01", "zzdemo-01")
    r1 = scan_load.scan_load("2099-01")
    print("scan result:", [x["result"] for x in r1["results"]],
          "| inserted:", r1["results"][0]["inserted"])
    show_target(conn, "หลังรอบ 1")

    print("\n" + "=" * 64)
    print("รอบ 2 (cycle 2099-02): P1002 Active->Resigned, ลบ P1003 ออกจาก source")
    print("  -> scan (คาดหวัง UPDATE 1 + DELETE 1 + NOCHANGE 1)")
    print("=" * 64)
    src_set(conn, [("P1001", "Somchai A.", "Active"),
                   ("P1002", "Suda B.", "Resigned")])  # P1003 หาย = ถูกลบ
    approve(conn, "2099-02", "zzdemo-02")
    r2 = scan_load.scan_load("2099-02")
    res2 = r2["results"][0]
    print("scan result:", res2["result"],
          "| inserted:", res2["inserted"], "updated:", res2["updated"],
          "deleted:", res2["deleted"], "nochange:", res2["nochange"])
    show_target(conn, "หลังรอบ 2")
    show_log(conn)

    print("\n>>> P1003 ไม่หายจาก target แต่มีแถว row_state='DELETED' (track การลบ)")
    print(">>> P1002 มี 2 แถว: Active(ปิด is_active=0) + Resigned(is_active=1) = เก็บประวัติ")

    cleanup(conn)
    conn.close()
    print("\n(cleanup ข้อมูล DEMO1 เรียบร้อย)")


if __name__ == "__main__":
    main()
