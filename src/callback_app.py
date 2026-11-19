"""FastAPI callback endpoint that takes Approve/Reject results from Power Automate.

Power Automate posts to /approval/callback so all the decision logic lives here,
in one place, behind tested stores. Each request runs through auth, payload
validation, an optional authorization check, the status stamp, and the
idempotency/audit step, then returns JSON that Teams shows back to the user.
"""

from __future__ import annotations

import hmac
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

# ให้ import _db และ store ได้ไม่ว่ารันจากที่ไหน
_SRC = Path(__file__).resolve().parent
_ROOT = _SRC.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
from audit_store import ApprovalAuditStore, ApprovalDecision  # noqa: E402
from config_store import ConfigStore  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"
_AUDIT_TABLE = f"{_SCHEMA}.approval_log"
_CALLBACK_TOKEN = os.environ.get("CALLBACK_TOKEN", "").strip()
# เทียบ UPN แทน object id ได้เฉพาะช่วง POC/เปลี่ยนผ่าน (default ปิด = prod)
_ALLOW_UPN_FALLBACK = os.environ.get("CALLBACK_ALLOW_UPN_FALLBACK", "").strip() == "1"
# fail-closed: token ว่าง = ปฏิเสธทุก request. ยอมข้าม auth ได้เฉพาะเมื่อตั้ง
# CALLBACK_ALLOW_NO_AUTH=1 โดยเจตนา (dev/ทดสอบ local เท่านั้น) — กันเผลอ deploy
# แบบเปิดโล่ง (เดิม token ว่าง = ข้าม auth เงียบ ๆ ซึ่งอันตรายบน production)
_ALLOW_NO_AUTH = os.environ.get("CALLBACK_ALLOW_NO_AUTH", "").strip() == "1"
_log = logging.getLogger("approval.callback")

if not _CALLBACK_TOKEN and _ALLOW_NO_AUTH:
    _log.warning("callback auth DISABLED (CALLBACK_TOKEN ว่าง + CALLBACK_ALLOW_NO_AUTH=1) "
                 "— dev เท่านั้น ห้ามใช้บน production")

app = FastAPI(title="Approval Callback", version="1.0")


class CallbackPayload(BaseModel):
    decision: str
    event_id: str
    cycle_id: str
    request_id: str
    card_version: int
    responder_email: str
    responder_object_id: str = ""
    context_json: str = "{}"  # Power Automate ยังส่งมา: รับไว้แต่ไม่เก็บลง DB แล้ว
    source_key: str = ""
    routing_value: str = ""


def _check_auth(authorization: Optional[str]) -> None:
    """Check the Bearer token (fail-closed).

    token ว่าง = ปฏิเสธ (503) เว้นแต่ตั้ง CALLBACK_ALLOW_NO_AUTH=1 โดยเจตนา (dev).
    เดิม token ว่าง = ข้าม auth เงียบ ๆ ซึ่งเปิดช่องให้ใครก็ approve ได้ถ้าเผลอ
    deploy โดยไม่ตั้ง token.
    """
    if not _CALLBACK_TOKEN:
        if _ALLOW_NO_AUTH:
            return  # dev: ยอมข้าม auth แบบตั้งใจ (มี log เตือนตอน import แล้ว)
        # production safety: ไม่มี token = ไม่พร้อมรับ ปฏิเสธไว้ก่อน
        raise HTTPException(status_code=503,
                            detail="callback auth not configured")
    expected = f"Bearer {_CALLBACK_TOKEN}"
    # เทียบแบบ constant-time กัน timing attack. เทียบเป็น bytes เพราะ compare_digest กับ str
    # ที่มีอักขระไม่ใช่ ASCII จะ raise TypeError (กลายเป็น 500 แทน 401)
    if not hmac.compare_digest((authorization or "").encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/approval/callback")
def approval_callback(
    payload: CallbackPayload,
    authorization: Optional[str] = Header(default=None),
) -> dict:
    _check_auth(authorization)

    decision = payload.decision.upper()
    event = ApprovalDecision(
        event_id=payload.event_id, request_id=payload.request_id,
        cycle_id=payload.cycle_id, card_version=int(payload.card_version),
        decision=decision, responded_by=payload.responder_email,
        responded_at=_now_iso(),
        source_key=payload.source_key, routing_value=payload.routing_value,
        responder_object_id=payload.responder_object_id,
    )
    try:
        event.validate()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"invalid payload: {type(e).__name__}") from e

    conn = connect()
    try:
        status_store = ApprovalStatusStore(conn, _STATUS_TABLE)
        audit_store = ApprovalAuditStore(conn, _AUDIT_TABLE)

        # authorize แบบ fail-closed: ไม่รู้ว่าใครมีสิทธิ์ = ไม่ให้ผ่าน
        # scope (source_key/routing_value) อ่านจากแถวการ์ดที่ระบบเก็บเอง ไม่เชื่อ payload
        row = status_store.get(event.cycle_id, event.request_id)
        if row is None:
            return _deny(event, "UNKNOWN_REQUEST")
        rule = ConfigStore(conn, _SCHEMA).resolve_routing(
            row.get("source_key") or "", row.get("routing_value") or "")
        if not rule:
            return _deny(event, "NO_ROUTING_CONFIG")
        responder_role, acted_on_behalf_of = _resolve_role(
            rule, resp_oid=payload.responder_object_id,
            resp_upn=event.responded_by, escalated=row.get("escalated_at") is not None,
        )
        if responder_role is None:
            return _deny(event, "NOT_OWNER_OR_ADMIN")

        event = replace(event, responder_role=responder_role,
                        acted_on_behalf_of=acted_on_behalf_of)

        # กันกดซ้ำก่อน ค่อยเปลี่ยนสถานะ ถ้า claim ไม่ผ่านแปลว่าเคยกดมาแล้ว
        try:
            claimed = audit_store.claim(event)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"event conflict: {e}") from e
        if not claimed:
            return {"status": "DUPLICATE_IGNORED",
                    "event_id": event.event_id, "request_id": event.request_id}

        # ประทับสถานะ เช็คการ์ดใบล่าสุดและวันหมดอายุแบบ atomic
        try:
            stamp = status_store.mark_decision(
                cycle_id=event.cycle_id, request_id=event.request_id,
                card_version=event.card_version, decision=event.decision,
                responded_by=event.responded_by, responded_at=event.responded_at,
                responder_role=responder_role,
            )
        except Exception as e:  # noqa: BLE001
            # claim ผ่านแล้วแต่ stamp พัง: ต้องตั้ง FAILED ไม่งั้น audit ค้าง PROCESSING
            # แล้ว PA retry จะโดน DUPLICATE_IGNORED ทำให้การกดหาย
            try:
                conn.rollback()
                audit_store.fail(event, type(e).__name__)
            except Exception:  # noqa: BLE001
                pass
            raise HTTPException(status_code=500, detail="processing failed") from e
        if stamp == "NOT_PENDING" and _already_recorded(
                status_store.get(event.cycle_id, event.request_id), event):
            # retry ของคำตอบที่ถูกบันทึกไปแล้ว (รอบก่อน stamp ผ่านแต่ปิด audit ไม่สำเร็จ แล้ว PA ส่งซ้ำ)
            # แถวการ์ดเก็บคำตอบนี้ของคนนี้ที่ใบนี้อยู่แล้ว จึงตอบ COMPLETED ไม่ใช่ [Not Recorded]
            audit_store.complete(event)
            return {"status": "COMPLETED", "decision": event.decision,
                    "event_id": event.event_id, "request_id": event.request_id,
                    "cycle_id": event.cycle_id, "note": "already recorded"}
        if stamp != "APPLIED":
            # การ์ดไม่อยู่ในสถานะที่กดได้แล้ว ถือว่าจบ ปิด audit กันไม่ให้ประมวลซ้ำ
            # บันทึกเป็น IGNORED (ไม่ใช่ COMPLETED) เพื่อไม่ให้ log ดูเหมือนว่าคำตัดสินนี้ถูกใช้
            audit_store.ignore(event, stamp)
            return {"status": "REJECTED_STAMP", "reason": stamp,
                    "event_id": event.event_id, "request_id": event.request_id,
                    "cycle_id": event.cycle_id, "card_version": event.card_version}

        try:
            audit_store.complete(event)
        except Exception as e:  # noqa: BLE001
            audit_store.fail(event, type(e).__name__)
            raise HTTPException(status_code=500, detail="processing failed") from e

        return {"status": "COMPLETED", "decision": event.decision,
                "event_id": event.event_id, "request_id": event.request_id,
                "cycle_id": event.cycle_id}
    finally:
        conn.close()


_DECISION_STATUS = {"APPROVE": "APPROVED", "REJECT": "REJECTED"}


def _already_recorded(row: Optional[dict], event: ApprovalDecision) -> bool:
    """True if the card row already holds this decision, by this person, on this card version.

    That is only the case when an earlier delivery of the same event stamped the card and then
    failed to close its audit row, so the retry must report success instead of "not recorded".
    A different person, decision or card version is a real late click and stays IGNORED.
    """
    if not row:
        return False
    return (row.get("status") == _DECISION_STATUS.get(event.decision)
            and int(row.get("card_version") or 0) == int(event.card_version)
            and (row.get("responded_by") or "").strip().lower() == (event.responded_by or "").strip().lower()
            and (row.get("responder_role") or "") == (event.responder_role or ""))


def _match(cfg_oid: str, cfg_upn: str, resp_oid: str, resp_upn: str) -> bool:
    """Match a responder against one configured person (owner or admin).

    Object id is the authority. If the config has an object id, only a matching
    object id passes; a UPN match alone never does. UPN is used only when the
    config has no object id AND CALLBACK_ALLOW_UPN_FALLBACK=1 (POC/transition).
    """
    cfg_oid, cfg_upn = (cfg_oid or "").strip().lower(), (cfg_upn or "").strip().lower()
    resp_oid, resp_upn = (resp_oid or "").strip().lower(), (resp_upn or "").strip().lower()
    # เทียบเป็น bytes: compare_digest กับ str ที่ไม่ใช่ ASCII จะ raise TypeError
    if cfg_oid:
        return bool(resp_oid) and hmac.compare_digest(cfg_oid.encode("utf-8"), resp_oid.encode("utf-8"))
    # UPN fallback: ใช้ constant-time เทียบเช่นกัน (กัน timing side-channel ให้สม่ำเสมอ)
    return (_ALLOW_UPN_FALLBACK and bool(cfg_upn)
            and hmac.compare_digest(cfg_upn.encode("utf-8"), resp_upn.encode("utf-8")))


def _resolve_role(rule: dict, *, resp_oid: str, resp_upn: str, escalated: bool = False):
    """Return (role, acted_on_behalf_of); role is None when the responder is not allowed.

    การ์ดถูกส่งหา owner + admin พร้อมกันตั้งแต่แรก (ใครกดก่อนชนะ) ดังนั้น "ทั้ง
    owner และ admin กดได้เสมอ" — ไม่ผูกกับ escalated อีก (เดิม admin กดได้เฉพาะ
    หลัง escalate). พารามิเตอร์ escalated ยังรับไว้เพื่อความเข้ากันได้แต่ไม่ใช้
    บังคับสิทธิ์. ADMIN ที่กดถือว่ากดแทน owner (acted_on_behalf_of = owner upn).

    เมื่อ config "ไม่มี object_id" แล้วผ่านด้วย UPN fallback จะ log warning ไว้
    เป็น audit: รอบนั้น authz พึ่ง UPN ที่เชื่อจาก payload (อ่อนกว่า object_id).
    """
    if _match(rule.get("approver_object_id"), rule.get("approver_upn"), resp_oid, resp_upn):
        if not (rule.get("approver_object_id") or "").strip():
            _log.warning("authz ผ่านด้วย UPN fallback (owner ไม่มี object_id ใน config) "
                         "— ยืนยันตัวตนอ่อนกว่า object_id")
        return "OWNER", ""
    if _match(rule.get("admin_object_id"), rule.get("admin_upn"), resp_oid, resp_upn):
        if not (rule.get("admin_object_id") or "").strip():
            _log.warning("authz ผ่านด้วย UPN fallback (admin ไม่มี object_id ใน config) "
                         "— ยืนยันตัวตนอ่อนกว่า object_id")
        return "ADMIN", rule.get("approver_upn") or ""
    return None, ""


def _deny(event: ApprovalDecision, reason: str) -> dict:
    # ไม่ log email/object id ของผู้กด (PII) — พอให้ตามรอยด้วย event/request
    _log.warning("callback denied: reason=%s event_id=%s request_id=%s cycle_id=%s",
                 reason, event.event_id, event.request_id, event.cycle_id)
    return {"status": "UNAUTHORIZED_RESPONDER", "reason": reason,
            "event_id": event.event_id, "request_id": event.request_id}


def _now_iso() -> str:
    # responded_at เก็บเป็นเวลาไทย (ICT) ให้ตรงกับคอลัมน์อื่นใน DB
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=7))).isoformat()
