"""Demo สถานการณ์ VP แบบ "ไม่ลบข้อมูล" — รันแล้วทิ้งไว้ให้ตรวจใน DBeaver.

สถานการณ์ (ตรงตามตัวอย่าง VP):
  10:00  ODS: DEMO9 มี 2 ตำแหน่ง (EMP01 credit=1,000,000 status=Active, EMP02 Active)
  10:05  ส่ง Approval  -> clone_on_send ถ่ายภาพ v1
  10:10  ลูกค้าแก้ ODS: EMP01 credit=2,000,000 status=Resigned + เพิ่ม EMP99 + ลบ EMP02
  10:15  ผู้อนุมัติ Approve
  วันที่ 1: merge จาก snapshot -> non_sap_target ได้ "ชุด v1" (credit 1,000,000) ไม่ใช่ที่แก้

scope: source=HR_POSITION, company=DEMO9, cycle=2099-12 (ไม่ชนข้อมูลจริง 1000/2000)
** ไม่มี cleanup ** — ข้อมูลค้างใน DB ให้ตรวจ. ลบเองภายหลังด้วย sandbox/cleanup_demo9.py

รัน: DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib .venv/bin/python sandbox/demo_snapshot_keep.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
import snapshot_source as ss  # noqa: E402
import unified_load as ul  # noqa: E402

SRC = "HR_POSITION"      # ODS = dbo.ods_hr_position
CO = "DEMO9"
CYCLE = "2099-12"
REQ = "DEMO9-REQ"


def main():
    conn = connect()
    cur = conn.cursor()

    print("=" * 70)
    print("STEP 0: เคลียร์เฉพาะ scope DEMO9 ก่อนเริ่ม (กันค้างจากรอบก่อน) แล้ว seed ใหม่")
    cur.execute("DELETE FROM dbo.non_sap_target WHERE source_key=? AND company_code=?", SRC, CO)
    cur.execute("DELETE r FROM approval.approval_snapshot r JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id WHERE h.company_code=?", CO)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE company_code=?", CO)
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id=? AND request_id=?", CYCLE, REQ)
    cur.execute("DELETE FROM approval.scan_load_log WHERE company_code=?", CO)
    cur.execute("DELETE FROM ops.source_load_status WHERE source_key=? AND company_code=?", SRC, CO)
    cur.execute("DELETE FROM dbo.ods_hr_position WHERE company_code=?", CO)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key=? AND routing_value=?", SRC, CO)
    conn.commit()

    # routing_rule สำหรับ DEMO9
    cur.execute("INSERT INTO approval.routing_rule (source_key, routing_value, approver_upn, target_table, active) "
                "VALUES (?, ?, 'demo@example.com', 'dbo.non_sap_target', 1)", SRC, CO)
    # 10:00 ODS v1
    cur.execute("INSERT INTO dbo.ods_hr_position (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                "VALUES (?, 'EMP01', 'ABC Company', 'Active', '2099-12-01', ?, NULL)", CO, '{"credit_limit":"1000000"}')
    cur.execute("INSERT INTO dbo.ods_hr_position (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                "VALUES (?, 'EMP02', 'Second Co', 'Active', '2099-12-01', ?, NULL)", CO, '{"credit_limit":"500000"}')
    conn.commit()
    print("  seeded ODS v1: EMP01(credit=1,000,000, Active), EMP02(Active)")

    print("=" * 70)
    print("STEP 1 (10:05): ส่ง Approval -> clone_on_send ถ่ายภาพ v1")
    snap = ss.clone_on_send(source_key=SRC, company=CO, cycle=CYCLE, request_id=REQ, card_version=1)
    print(f"  snapshot: {snap['status']}, row_count={snap['row_count']}, header_id={snap['snapshot_header_id']}")

    print("=" * 70)
    print("STEP 2 (10:10): ลูกค้าแก้ ODS หลังส่ง")
    cur.execute("UPDATE dbo.ods_hr_position SET record_status='Resigned', attributes_json=? WHERE company_code=? AND business_key='EMP01'", '{"credit_limit":"2000000"}', CO)
    cur.execute("INSERT INTO dbo.ods_hr_position (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                "VALUES (?, 'EMP99', 'New Added', 'Active', '2099-12-10', ?, NULL)", CO, '{"credit_limit":"999"}')
    cur.execute("DELETE FROM dbo.ods_hr_position WHERE company_code=? AND business_key='EMP02'", CO)
    conn.commit()
    print("  ODS แก้แล้ว: EMP01->credit 2,000,000/Resigned, +EMP99, -EMP02")

    print("=" * 70)
    print("STEP 3 (10:15): ผู้อนุมัติ Approve (card_version=1)")
    cur.execute("INSERT INTO approval.approval_status "
                "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, responded_at, updated_at) "
                "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), DATEADD(HOUR, 7, SYSUTCDATETIME()))", CYCLE, REQ, SRC, CO)
    conn.commit()
    print("  approval_status: APPROVED cv=1")

    print("=" * 70)
    print("STEP 4 (วันที่ 1): merge จาก snapshot -> non_sap_target")
    r = ul.merge_one(SRC, CO, CYCLE, request_id=REQ, card_version=1)
    print(f"  merge: result={r.get('result')}, inserted={r.get('inserted')}, updated={r.get('updated')}, deleted={r.get('deleted')}")

    print("=" * 70)
    print("ผลลัพธ์เปรียบเทียบ (ODS สด vs snapshot vs target):")
    print("-- ODS สด (ถูกแก้แล้ว) --")
    cur.execute("SELECT business_key, record_status, attributes_json FROM dbo.ods_hr_position WHERE company_code=? ORDER BY business_key", CO)
    for row in cur.fetchall(): print("   ", tuple(row))
    print("-- snapshot (ชุดที่ส่งอนุมัติ = v1) --")
    cur.execute("SELECT business_key, record_status, attributes_json FROM approval.approval_snapshot WHERE company_code=? AND card_version=1 ORDER BY business_key", CO)
    for row in cur.fetchall(): print("   ", tuple(row))
    print("-- non_sap_target (is_active=1) ควรตรงกับ snapshot ไม่ใช่ ODS --")
    cur.execute("SELECT business_key, record_status, attributes_json, row_state FROM dbo.non_sap_target WHERE source_key=? AND company_code=? AND is_active=1 ORDER BY business_key", SRC, CO)
    for row in cur.fetchall(): print("   ", tuple(row))

    conn.close()
    print("=" * 70)
    print("ข้อมูลค้างไว้ให้ตรวจ (ไม่ลบ). SQL สำหรับ DBeaver:")
    print(f"""
-- ชุดที่ส่งอนุมัติ (snapshot)
SELECT h.cycle_id, h.card_version, h.row_count, h.captured_at, r.business_key, r.record_name, r.record_status, r.attributes_json
FROM approval.approval_snapshot_header h
JOIN approval.approval_snapshot r ON r.snapshot_header_id = h.snapshot_header_id
WHERE h.company_code = '{CO}' ORDER BY r.business_key;

-- ODS สด (ถูกลูกค้าแก้) — ต่างจาก snapshot
SELECT * FROM dbo.ods_hr_position WHERE company_code = '{CO}' ORDER BY business_key;

-- ปลายทางหลัง Approve — ต้องตรงกับ snapshot ไม่ใช่ ODS
SELECT business_key, record_status, attributes_json, row_state, is_active, cycle_id, load_batch_key
FROM dbo.non_sap_target WHERE source_key='{SRC}' AND company_code='{CO}' ORDER BY business_key, row_sk;

-- log การ merge
SELECT result, source_count, inserted_count, updated_count, deleted_count, finished_at
FROM approval.scan_load_log WHERE company_code='{CO}' ORDER BY log_id DESC;
""")
    print("ลบทีหลังด้วย: DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib .venv/bin/python sandbox/cleanup_demo9.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
