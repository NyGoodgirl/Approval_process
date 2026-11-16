"""Build the Adaptive Card and payload for Power Automate.

Pure Python with no database dependency: it takes a context dict and returns a
ready-to-send payload. The Approve and Reject buttons carry all the data the
callback endpoint needs to identify and act on the decision.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

_TH = timezone(timedelta(hours=7))


def _fmt_th(iso_ts: str) -> str:
    """Format a timestamp (already Thai/ICT) for display on the card.

    ระบบเก็บ/ส่งเวลาเป็นไทย (ICT) อยู่แล้ว: ISO ที่มี offset +07:00 จะไม่ถูกเลื่อนซ้ำ
    (astimezone(_TH) = ค่าเดิม) และค่าที่ไม่มี tz ถือเป็นเวลาไทย.
    """
    if not iso_ts:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except ValueError:
        return iso_ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TH)
    return dt.astimezone(_TH).strftime("%Y-%m-%d %H:%M")


def build_payload(
    *,
    event_id: str,
    request_id: str,
    cycle_id: str,
    source_system: str,
    card_version: int,
    expires_at: str,
    record_count: int,
    routing_value: str,
    target_table: str,
    source_key: str,
    title: str,
    approver_upn: str,
    approver_object_id: str = "",
    view_query_url: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    summary_metrics: Optional[Dict[str, int]] = None,
    submitted_at_utc: Optional[str] = None,
    escalated: bool = False,
    owner_upn: str = "",
    recipients: Optional[list] = None,
    company_name: str = "",
    company_short_name: str = "",
) -> Dict[str, Any]:
    """Return the payload envelope with its Adaptive Card.

    recipients = รายชื่อผู้รับการ์ด (owner + admin) ที่ Power Automate ต้องส่งถึง
    "พร้อมกัน" ใครกดก่อนชนะ — แต่ละตัวเป็น dict {upn, object_id, role}. ถ้าไม่ส่งมา
    จะ fallback เป็น [approver_upn] คนเดียว (เข้ากันได้กับของเดิม). ฟิลด์
    expected_approver_* ยังคงไว้ (= คนแรกใน recipients) เพื่อ flow เก่าที่อ่านค่าเดี่ยว.

    When escalated is True the card shows an escalation banner naming the owner.
    If view_query_url is empty the "View records / query" button is omitted.
    """
    submitted = submitted_at_utc or datetime.now(_TH).isoformat()
    context_json = json.dumps(context or {}, ensure_ascii=False, separators=(",", ":"))
    source_label = "NON SAP" if source_system == "NON_SAP" else "SAP"
    # แสดงรหัสพร้อมชื่อบริษัท (ถ้ามี) เช่น "0740 - SCG Packaging Public Company Limited (SCGP)"
    company_label = routing_value or "-"
    if company_name:
        company_label = f"{routing_value} - {company_name}"
        if company_short_name:
            company_label += f" ({company_short_name})"

    def action(title_: str, decision: str, style: str) -> Dict[str, Any]:
        return {
            "type": "Action.Submit", "title": title_, "style": style,
            "id": decision.lower(),
            "data": {
                "decision": decision, "event_id": event_id, "request_id": request_id,
                "cycle_id": cycle_id, "source_system": source_system,
                "card_version": card_version, "expires_at": expires_at,
                "record_count": record_count, "source_key": source_key,
                "routing_value": routing_value,
                "context_json": context_json,
            },
        }

    summary_body = []
    if summary_metrics:
        summary_body = [{
            "type": "FactSet", "spacing": "Medium",
            "facts": [{"title": str(k), "value": str(v)} for k, v in summary_metrics.items()],
        }]

    escalation_body = []
    if escalated:
        on_behalf = f" (on behalf of {owner_upn})" if owner_upn else ""
        escalation_body = [{
            "type": "TextBlock",
            "text": f"⚠ Escalated — approver did not respond before the deadline{on_behalf}",
            "weight": "Bolder", "color": "Warning", "wrap": True,
        }]

    card = {
        "type": "AdaptiveCard", "version": "1.5",
        "body": [
            *escalation_body,
            {"type": "TextBlock", "text": "Approval required", "weight": "Bolder",
             "size": "Large", "color": "Accent", "wrap": True},
            {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
            {"type": "FactSet", "facts": [
                {"title": "Cycle / Month", "value": cycle_id},
                {"title": "Company", "value": company_label},
                {"title": "Source system", "value": source_label},
                {"title": "Records in scope", "value": str(record_count)},
            ]},
            *summary_body,
            {"type": "FactSet", "spacing": "Medium", "facts": [
                {"title": "Submitted", "value": _fmt_th(submitted)},
                {"title": "Expires", "value": _fmt_th(expires_at)},
            ]},
        ],
        "actions": [
            # ไม่มี URL (export ล้ม/ปิดไว้) = ไม่แสดงปุ่ม ดีกว่าโชว์ลิงก์หลอก
            *([{"type": "Action.OpenUrl", "title": "View records / query", "url": view_query_url}]
              if view_query_url else []),
            action("Approve", "APPROVE", "positive"),
            action("Reject", "REJECT", "destructive"),
        ],
    }
    # recipients: ส่งหาทุกคนในรายการพร้อมกัน (owner + admin). default = approver คนเดียว.
    recipient_list = recipients or [{
        "upn": approver_upn, "object_id": approver_object_id, "role": "OWNER",
    }]
    return {
        "type": "message",
        "approval": {
            # ผู้รับทั้งหมด (Power Automate loop ส่งการ์ดถึงทุกคน ใครกดก่อนชนะ)
            "recipients": recipient_list,
            # เก็บค่าเดี่ยวไว้ = คนแรกในรายการ เพื่อ flow เก่าที่อ่าน expected_approver_*
            "expected_approver_upn": recipient_list[0]["upn"],
            "expected_approver_object_id": recipient_list[0].get("object_id") or "",
            "cycle_id": cycle_id, "request_id": request_id,
            "card_version": card_version, "expires_at": expires_at,
            # ฟิลด์เพิ่มให้ flow ใช้แสดงในอีเมล (ไม่กระทบฟิลด์เดิม)
            "source_key": source_key, "routing_value": routing_value,
            "company_name": company_name, "company_short_name": company_short_name,
            "source_system": source_system,
        },
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "contentUrl": None, "content": card,
        }],
    }
