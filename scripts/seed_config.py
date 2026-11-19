"""Seed config ตัวอย่าง 1 ชุด ลง source_registry + routing_rule.

ชุดตัวอย่าง (ตรงกับ HR-POSITION ในคู่มือเดิม):
  source_registry: HR_POSITION (NON_SAP)
  routing_rule   : HR_POSITION + company '1000' -> approver (อ่านจาก .env)

approver_upn อ่านจาก env APPROVAL_APPROVER_UPN (ไม่ hardcode อีเมลจริงในโค้ด).
object_id อ่านจาก env APPROVAL_APPROVER_OBJECT_ID (ว่างได้สำหรับ POC).

LEGACY: HR_POSITION เลิกใช้แล้ว สคริปต์นี้จะเปิดมันกลับ (active = 1) จึงปฏิเสธการรัน
เว้นแต่ใส่ --i-know-this-is-legacy (ใช้กับ DB ทดลองเท่านั้น). ผู้อนุมัติจริงตั้งใน SharePoint List.

รัน: py scripts/seed_config.py --i-know-this-is-legacy
idempotent: ใช้ MERGE (upsert) -> รันซ้ำได้ ไม่ซ้ำแถว
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

_SCHEMA = "approval"

# ค่าตัวอย่าง (แก้ได้ตามต้องการ)
SOURCE_KEY = "HR_POSITION"
SOURCE_SYSTEM = "NON_SAP"
SOURCE_TABLE = "dbo.hr_position"
ROUTING_COL = "company_code"
ID_COL = "position_id"
APPROVAL_TYPE = "HR"
ROUTING_VALUE = "1000"
TARGET_TABLE = "dbo.hr_position_scd2"


def _upsert_source(cur) -> None:
    cur.execute(
        f"""
        MERGE [{_SCHEMA}].[source_registry] AS t
        USING (SELECT ? AS source_key) AS s ON t.source_key = s.source_key
        WHEN MATCHED THEN UPDATE SET
            source_system = ?, source_table = ?, routing_col = ?, id_col = ?,
            approval_type = ?, active = 1, updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME())
        WHEN NOT MATCHED THEN INSERT
            (source_key, source_system, source_table, routing_col, id_col, approval_type, active)
            VALUES (?, ?, ?, ?, ?, ?, 1);
        """,
        SOURCE_KEY,
        SOURCE_SYSTEM, SOURCE_TABLE, ROUTING_COL, ID_COL, APPROVAL_TYPE,
        SOURCE_KEY, SOURCE_SYSTEM, SOURCE_TABLE, ROUTING_COL, ID_COL, APPROVAL_TYPE,
    )


def _upsert_rule(cur, approver_upn: str, approver_object_id: str,
                 admin_upn: str, admin_object_id: str) -> None:
    cur.execute(
        f"""
        MERGE [{_SCHEMA}].[routing_rule] AS t
        USING (SELECT ? AS source_key, ? AS routing_value) AS s
            ON t.source_key = s.source_key AND t.routing_value = s.routing_value
        WHEN MATCHED THEN UPDATE SET
            approver_upn = ?, approver_object_id = ?,
            admin_upn = ?, admin_object_id = ?, target_table = ?,
            active = 1, updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME())
        WHEN NOT MATCHED THEN INSERT
            (source_key, routing_value, approver_upn, approver_object_id,
             admin_upn, admin_object_id, target_table, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1);
        """,
        SOURCE_KEY, ROUTING_VALUE,
        approver_upn, approver_object_id or None,
        admin_upn or None, admin_object_id or None, TARGET_TABLE,
        SOURCE_KEY, ROUTING_VALUE, approver_upn, approver_object_id or None,
        admin_upn or None, admin_object_id or None, TARGET_TABLE,
    )


def main() -> int:
    # HR_POSITION is a retired test source. Running this would switch it back on (active = 1),
    # send real cards for it on the 25th and block the monthly snapshot (mixed WIDE + CANONICAL).
    # Approvers now come from the SharePoint list (src/sync_routing_from_sharepoint.py).
    if "--i-know-this-is-legacy" not in sys.argv[1:]:
        print("REFUSED: seed_config.py re-activates the retired HR_POSITION source "
              "(source_registry + routing_rule active = 1).\n"
              "Approvers are set in the SharePoint list 'Approver Config' and synced by "
              "src/sync_routing_from_sharepoint.py.\n"
              "Run with --i-know-this-is-legacy only on a throw-away database.", file=sys.stderr)
        return 2
    approver_upn = os.environ.get("APPROVAL_APPROVER_UPN", "").strip()
    approver_object_id = os.environ.get("APPROVAL_APPROVER_OBJECT_ID", "").strip()
    admin_upn = os.environ.get("APPROVAL_ADMIN_UPN", "").strip()
    admin_object_id = os.environ.get("APPROVAL_ADMIN_OBJECT_ID", "").strip()
    if not approver_upn:
        print("ERROR: ยังไม่ตั้ง APPROVAL_APPROVER_UPN ใน .env "
              "(อีเมล/UPN ของผู้อนุมัติที่จะรับการ์ด)", file=sys.stderr)
        return 1

    conn = connect()
    cur = conn.cursor()
    _upsert_source(cur)
    _upsert_rule(cur, approver_upn, approver_object_id, admin_upn, admin_object_id)
    conn.commit()

    # ยืนยันว่ามีข้อมูล
    cur.execute(f"SELECT COUNT(*) FROM [{_SCHEMA}].[source_registry] WHERE source_key = ?", SOURCE_KEY)
    n_src = cur.fetchone()[0]
    cur.execute(
        f"SELECT COUNT(*) FROM [{_SCHEMA}].[routing_rule] WHERE source_key = ? AND routing_value = ?",
        SOURCE_KEY, ROUTING_VALUE,
    )
    n_rule = cur.fetchone()[0]
    conn.close()

    print("seed สำเร็จ")
    print(f"  source_registry: {n_src} แถว (source_key={SOURCE_KEY})")
    print(f"  routing_rule   : {n_rule} แถว ({SOURCE_KEY}/{ROUTING_VALUE} -> owner={approver_upn}"
          + (f", admin={admin_upn}" if admin_upn else ", admin=(ยังไม่ตั้ง)") + ")")
    return 0 if (n_src and n_rule) else 1


if __name__ == "__main__":
    raise SystemExit(main())
