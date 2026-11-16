"""ทดสอบยิงการ์ดหา natthawu@scg.com โดยตรง (ไม่ต่อ Azure SQL).

เหตุผล: เครื่อง macOS นี้ไม่มี ODBC driver/manager -> send_card.py (ที่ต้องต่อ DB) รันไม่ได้.
สคริปต์นี้ทดสอบ "เส้นทางส่งการ์ด" ล้วน ๆ:
  - อ่าน POWER_AUTOMATE_FLOW_URL จาก .env เอง (ไม่ต้องใช้ python-dotenv)
  - ปั้น payload ด้วย card_builder.build_payload (โค้ดจริงของโปรเจค)
  - ตั้ง expected_approver_upn = natthawu@scg.com
  - ยิงผ่าน pa_client.PowerAutomateApprovalClient (โค้ดจริง)

ค่า routing/source เป็นค่าจำลองสำหรับทดสอบ (ไม่แตะ DB, ไม่ register_send).

รัน: python3 run/_test_send_scg.py
"""

from __future__ import annotations

import sys
import uuid
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import now_ict  # noqa: E402

from card_builder import build_payload  # noqa: E402
from pa_client import PowerAutomateApprovalClient  # noqa: E402

APPROVER_UPN = "natthawu@scg.com"


def _load_flow_url() -> str:
    """อ่าน POWER_AUTOMATE_FLOW_URL จาก .env ตรง ๆ (ไม่พึ่ง lib ภายนอก)."""
    env_path = _ROOT / ".env"
    if not env_path.exists():
        raise SystemExit("ไม่พบไฟล์ .env")
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("POWER_AUTOMATE_FLOW_URL="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("ไม่พบ POWER_AUTOMATE_FLOW_URL ใน .env")


def main() -> int:
    flow_url = _load_flow_url()
    if not flow_url:
        raise SystemExit("POWER_AUTOMATE_FLOW_URL ว่าง — ตั้งค่าใน .env ก่อน")

    now = now_ict()
    expires_at = (now + timedelta(hours=24)).isoformat()
    event_id = str(uuid.uuid4())

    payload = build_payload(
        event_id=event_id,
        request_id="TEST-SCG",
        cycle_id="2026-11",
        source_system="NON_SAP",
        card_version=1,
        expires_at=expires_at,
        record_count=1,
        routing_value="1000",
        target_table="dbo.hr_position_target",
        source_key="HR_POSITION",
        title="TEST ยิงการ์ดหา natthawu@scg.com",
        approver_upn=APPROVER_UPN,
        approver_object_id="",
        context={"environment": "poc", "test": "send-to-scg"},
        summary_metrics={"IN_SCOPE": 1},
    )

    print(f"approver (expected_approver_upn) = {payload['approval']['expected_approver_upn']}")
    print(f"event_id = {event_id}")
    print("กำลังยิงไป Power Automate ...")

    client = PowerAutomateApprovalClient(flow_url=flow_url)
    status = client.send(payload)
    print(f"สำเร็จ: Power Automate ตอบ HTTP {status}")
    print("หมายเหตุ: 2xx = PA รับ request แล้ว; การ์ดจะถึง natthawu@scg.com จริงหรือไม่")
    print("ขึ้นกับการตั้งค่า flow ปลายทาง (อาจส่งตาม approver ที่ส่งไป หรือ hardcode ผู้รับ).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
