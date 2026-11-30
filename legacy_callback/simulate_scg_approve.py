"""Sandbox simulator — จำลองฝั่ง SCG (Tenant B): ผู้รับกด Approve/Reject แล้วยิงผลกลับ.

จำลองครบวงจร cross-tenant (C) โดยไม่ต้องมี Power Automate/Teams จริง:

  Tenant A (MSC)  : build_payload()  ← โค้ดจริง สร้าง Adaptive Card + envelope
       │ (จำลอง webhook ข้าม tenant — ที่นี่แทนด้วยการส่ง dict ในเครื่อง)
       ▼
  Tenant B (SCG)  : ผู้รับ natthawu@scg.com "เห็นการ์ด" (เราพิมพ์สรุปการ์ดออกมา)
       │            แล้ว "กดปุ่ม" Approve/Reject (--decision)
       ▼
  Flow A2 (MSC)   : ยิงผล (data ที่ฝังในปุ่ม + responder + comment) กลับมาที่
                    callback endpoint (mock_callback_server) พร้อม Bearer CALLBACK_TOKEN

ปุ่ม Approve/Reject ของการ์ดจริงฝัง `data` อะไรบ้าง -> ใช้ค่านั้นปั้น callback payload
ให้ schema ตรงกับที่ callback_app.CallbackPayload คาดหวังเป๊ะ.

รัน (ต้องเปิด mock_callback_server ไว้ก่อน):
  python3 legacy_callback/simulate_scg_approve.py --decision APPROVE
  python3 legacy_callback/simulate_scg_approve.py --decision REJECT --comment "ข้อมูลไม่ครบ"
  python3 legacy_callback/simulate_scg_approve.py --decision APPROVE --duplicate   # ยิงซ้ำ event เดิม
  python3 legacy_callback/simulate_scg_approve.py --callback-url http://localhost:9000/approval/callback
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

from card_builder import build_payload  # noqa: E402 — โค้ดจริง

APPROVER_UPN = "natthawu@scg.com"
APPROVER_OID = "scg-sandbox-oid-0001"  # จำลอง object id ผู้รับฝั่ง SCG
_ICT = timezone(timedelta(hours=7))  # ระบบใช้เวลาไทย (ICT) ทั้งระบบ


def _load_env_value(key: str) -> str:
    env_path = _ROOT / ".env"
    if not env_path.exists():
        return ""
    prefix = f"{key}="
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("#") or not line:
            continue
        if line.startswith(prefix):
            return line.split("=", 1)[1].strip()
    return ""


def _build_card(event_id: str, card_version: int) -> Dict[str, Any]:
    """สร้าง Adaptive Card + envelope ด้วยโค้ดจริง (เหมือน Flow A1 ฝั่ง MSC)."""
    now = datetime.now(_ICT)
    expires_at = (now + timedelta(hours=24)).isoformat()
    return build_payload(
        event_id=event_id,
        request_id="SANDBOX-SCG",
        cycle_id="2026-11",
        source_system="NON_SAP",
        card_version=card_version,
        expires_at=expires_at,
        record_count=1,
        routing_value="1000",
        target_table="dbo.hr_position_target",
        source_key="HR_POSITION",
        title="SANDBOX cross-tenant approve card -> natthawu@scg.com",
        approver_upn=APPROVER_UPN,
        approver_object_id=APPROVER_OID,
        context={"environment": "sandbox", "flow": "cross-tenant-C"},
        summary_metrics={"IN_SCOPE": 1},
    )


def _print_card_summary(payload: Dict[str, Any]) -> None:
    card = payload["attachments"][0]["content"]
    approval = payload["approval"]
    print("-" * 64)
    print("  [SCG] ผู้รับเห็นการ์ดใน Teams:")
    for block in card["body"]:
        if block.get("type") == "TextBlock":
            print(f"    • {block['text']}")
        elif block.get("type") == "FactSet":
            for fact in block["facts"]:
                print(f"       - {fact['title']}: {fact['value']}")
    titles = [a["title"] for a in card["actions"]]
    print(f"    ปุ่ม: {', '.join(titles)}")
    print(f"    expected_approver_upn = {approval['expected_approver_upn']}")
    print("-" * 64)


def _extract_button_data(payload: Dict[str, Any], decision: str) -> Dict[str, Any]:
    """ดึง `data` ที่ฝังในปุ่ม Approve/Reject ของการ์ด (เหมือน Teams ส่งกลับตอนกด)."""
    for action in payload["attachments"][0]["content"]["actions"]:
        if action.get("id") == decision.lower():
            return dict(action["data"])
    raise SystemExit(f"ไม่พบปุ่ม decision={decision} ในการ์ด")


def _post_callback(url: str, token: str, body: Dict[str, Any]) -> None:
    data = json.dumps(body, ensure_ascii=True).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp_body = resp.read().decode("utf-8")
            print(f"  [MSC Flow A2] callback ตอบ HTTP {resp.status}: {resp_body}")
    except urllib.error.HTTPError as err:
        print(f"  [MSC Flow A2] callback ตอบ HTTP {err.code}: {err.read().decode('utf-8')}")
        raise SystemExit(1)
    except urllib.error.URLError as err:
        print(f"  ยิง callback ไม่ได้: {err}. เปิด mock_callback_server ไว้หรือยัง?")
        raise SystemExit(1)


def main() -> int:
    ap = argparse.ArgumentParser(description="จำลอง SCG กด Approve/Reject แล้วยิงผลกลับ callback")
    ap.add_argument("--decision", choices=["APPROVE", "REJECT"], default="APPROVE")
    ap.add_argument("--comment", default="")
    ap.add_argument("--card-version", type=int, default=1)
    ap.add_argument("--callback-url", default="http://localhost:8080/approval/callback")
    ap.add_argument("--event-id", default="", help="กำหนด event_id เอง (ไว้ทดสอบ duplicate)")
    ap.add_argument("--duplicate", action="store_true",
                    help="ยิงซ้ำ 2 ครั้งด้วย event_id เดิม (ทดสอบ idempotency)")
    args = ap.parse_args()

    token = _load_env_value("CALLBACK_TOKEN")
    event_id = args.event_id or str(uuid.uuid4())

    print("=" * 64)
    print(" SANDBOX: จำลองวงจร cross-tenant (C) MSC -> SCG -> callback MSC")
    print("=" * 64)
    print(f"  [MSC Flow A1] สร้างการ์ด (event_id={event_id}, v{args.card_version})")

    payload = _build_card(event_id, args.card_version)
    print("  [webhook] ส่งการ์ดข้าม tenant ไป SCG ... (จำลองในเครื่อง)")
    _print_card_summary(payload)

    # ผู้รับฝั่ง SCG "กดปุ่ม" -> ดึง data ที่ฝังในปุ่มนั้น
    print(f"  [SCG] natthawu@scg.com กดปุ่ม: {args.decision}"
          + (f' (comment="{args.comment}")' if args.comment else ""))
    btn = _extract_button_data(payload, args.decision)

    # ปั้น callback payload ให้ตรง schema ที่ callback_app.CallbackPayload คาดหวัง
    callback_body = {
        "decision": btn["decision"],
        "event_id": btn["event_id"],
        "cycle_id": btn["cycle_id"],
        "request_id": btn["request_id"],
        "card_version": btn["card_version"],
        "responder_email": APPROVER_UPN,
        "responder_object_id": APPROVER_OID,
        "comment": args.comment,
        "context_json": btn["context_json"],
        "source_key": btn["source_key"],
        "routing_value": btn["routing_value"],
    }

    print("  [webhook] SCG ยิงผลกลับ MSC (callback) ...")
    _post_callback(args.callback_url, token, callback_body)

    if args.duplicate:
        print("\n  -- ยิงซ้ำ event เดิม (ทดสอบ idempotency) --")
        _post_callback(args.callback_url, token, callback_body)

    print("=" * 64)
    print(" เสร็จ. ดู decision ทั้งหมดที่ callback: GET /log หรือดูไฟล์ callback_received.log.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
