"""Seed ข้อมูลตัวอย่าง (scope SEEDDEMO) แล้ว preview query:
'source ไหน / table ชื่ออะไร / approve หรือยัง / load หรือยัง' — ตอบคำถามแบบ
"source A table C โหลดหรือยัง" โดยตรง.

ไม่กระทบข้อมูลจริง: ใช้ source_key = 'SEED_SRC_A' (ไม่ชนของเดิม) และลบตัวเองได้ท้ายสุด
ด้วย sandbox/_seed_cleanup.py (สร้างคู่กันไว้).

รัน: .venv/bin/python sandbox/_seed_and_preview.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

SRC_A = "SEED_SRC_A"     # source A -> table C
CYCLE = "2027-06"


def main() -> None:
    conn = connect()
    cur = conn.cursor()

    # ---- 1) seed source_registry: source A ชี้ไปตาราง "Table C" ----
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.approval_status WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", SRC_A)

    cur.execute(
        "INSERT INTO approval.source_registry "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, active) "
        "VALUES (?, 'NON_SAP', 'Table C', 'company_code', 'business_key', 'HR', 1)",
        SRC_A)

    # ---- 2) seed routing_rule: company 1000 กับ 2000 ใช้ source A ----
    for company in ("1000", "2000"):
        cur.execute(
            "INSERT INTO approval.routing_rule "
            "(source_key, routing_value, approver_upn, target_table, active) "
            "VALUES (?, ?, 'owner@example.com', 'dbo.non_sap_target', 1)",
            SRC_A, company)

    # ---- 3) seed approval_status: 3 สถานการณ์ต่างกัน ----
    # company 1000: APPROVED แล้ว + โหลดเข้า target แล้ว (LOADED)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, "
        " responded_at, responded_by, target_table, source_key, routing_value, "
        " source_table, load_status, loaded_at, action) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, DATEADD(HOUR, 7, SYSUTCDATETIME()), 'owner@example.com', "
        " 'dbo.non_sap_target', ?, '1000', 'Table C', 'LOADED', DATEADD(HOUR, 7, SYSUTCDATETIME()), 'RESPONDED')",
        CYCLE, f"{SRC_A}:1000:REQ1", SRC_A)

    # company 2000: ยังรอ approve (PENDING) -> ยังไม่ถึงขั้น load
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, "
        " notified_at, target_table, source_key, routing_value, source_table, action, waiting) "
        "VALUES (?, ?, 'NON_SAP', 'PENDING', 1, DATEADD(HOUR, 7, SYSUTCDATETIME()), "
        " 'dbo.non_sap_target', ?, '2000', 'Table C', 'SENT', 'owner@example.com')",
        CYCLE, f"{SRC_A}:2000:REQ1", SRC_A)

    # ---- 4) seed scan_load_log: company 1000 มีประวัติการโหลดจริง ----
    cur.execute(
        "INSERT INTO approval.scan_load_log "
        "(run_id, cycle_id, request_id, company_code, source_key, result, "
        " source_count, active_before, inserted_count, updated_count, deleted_count, "
        " nochange_count, dry_run, post_snapshot, started_at, finished_at) "
        "VALUES ('seed-demo-run', ?, ?, '1000', ?, 'LOADED', 12, 0, 12, 0, 0, 0, 0, 0, "
        " DATEADD(HOUR, 7, SYSUTCDATETIME()), DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        CYCLE, f"{SRC_A}:1000:REQ1", SRC_A)

    conn.commit()
    print("seed เสร็จ -> preview ผล query ด้านล่าง\n")

    # ---- 5) preview: ตอบ "source A (Table C) approve หรือยัง / load หรือยัง" ----
    print("=" * 100)
    print("source A -> Table C : approve หรือยัง / load หรือยัง (ต่อ company)")
    print("=" * 100)
    cur.execute(
        "SELECT reg.source_key, reg.source_table, a.routing_value AS company_code, "
        "a.status AS approval_status, "
        "ISNULL(a.load_status, '(ยังไม่ถึงรอบโหลด)') AS load_status, "
        "a.target_table, "
        "CONVERT(varchar(19), a.responded_at, 120) AS responded_at, "
        "CONVERT(varchar(19), a.loaded_at, 120) AS loaded_at "
        "FROM approval.source_registry reg "
        "JOIN approval.approval_status a ON a.source_key = reg.source_key "
        "WHERE reg.source_key = ? AND a.cycle_id = ? "
        "ORDER BY a.routing_value", SRC_A, CYCLE)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    print(" | ".join(cols))
    print("-" * 100)
    for r in rows:
        print(" | ".join("" if v is None else str(v) for v in r))
    print(f"({len(rows)} rows)\n")

    print("=" * 100)
    print("รายละเอียดการโหลดจริง (scan_load_log) ของคู่ที่โหลดแล้ว")
    print("=" * 100)
    cur.execute(
        "SELECT l.cycle_id, l.source_key, l.company_code, l.result, "
        "l.inserted_count AS ins, l.updated_count AS upd, l.deleted_count AS del "
        "FROM approval.scan_load_log l WHERE l.source_key = ?", SRC_A)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    print(" | ".join(cols))
    print("-" * 100)
    for r in rows:
        print(" | ".join("" if v is None else str(v) for v in r))
    print(f"({len(rows)} rows)")

    conn.close()
    print("\n[หมายเหตุ] ข้อมูลนี้เป็น seed สำหรับทดสอบ (source_key=SEED_SRC_A) — "
          "ลบด้วย: .venv/bin/python sandbox/_seed_cleanup.py")


if __name__ == "__main__":
    main()
