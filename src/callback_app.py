"""Callback: read approval results from SharePoint, record them in the DB, answer by e-mail.
Power Automate no longer posts to a Python endpoint (no ngrok, no public URL). It keeps one item
per card recipient in the list "ApprovalLog": action=pending when the card goes out, then
approve or reject (with responded_at and responder_email) when the recipient clicks.
Every run (every 30 minutes, and once before the daily expire job):
  1. Click items (approve/reject, process_status new/failed/recorded) are taken oldest
     responded_at first, so when owner and admin both click the first click wins.
  2. Each goes through authorization (responder_email vs owner/admin, so approvers from another
     tenant work), an idempotency claim, the atomic status stamp and the audit step.
  3. Saved in the DB: process_status=recorded, the other recipient's pending item is deleted,
     a [Recorded] mail goes to the responder, then the item is deleted.
     Not saved (card already decided, stale, expired, not allowed, invalid): a [Not Recorded]
     mail with the reason goes to the responder and the item is deleted.
     DB error: process_status=failed, nothing is deleted, the next run retries.
     A recorded item whose mail failed stays "recorded"; the next run only mails and deletes.
  4. Items with action=error raise an alert to ADMIN_ALERT_EMAIL; error and no_response items
     are then deleted. An item that stays unrecorded for ALERT_AFTER_MINUTES also raises an alert.
--close-cycle YYYY-MM|auto (monthly, day 1 06:00) runs the pass, then deletes every item left
for that cycle. responded_at (written by Power Automate) is the click time used for ordering and
for the expiry check, so a click made before the card expired counts even when processed later.
Run: py src/callback_app.py [--dry-run] [--close-cycle auto]
Exit code: 0 ok, 1 some rows could not be recorded (retry next run), 2 error.
"""
from __future__ import annotations
import argparse
import hmac
import logging
import os
import re
import sys
import tempfile
import time
from dataclasses import replace
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))
try:  # โหลด .env ก่อน import โมดูลที่อ่าน env ตอน import
    from dotenv import load_dotenv
    load_dotenv(_SRC.parent / ".env")
except ImportError:  # pragma: no cover
    pass
from approval_store import ApprovalStatusStore  # noqa: E402
from audit_store import ApprovalAuditStore, ApprovalDecision  # noqa: E402
from config_store import ConfigStore  # noqa: E402
from approval_list import CLICK_ACTIONS, ApprovalListClient, graph_available  # noqa: E402
_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"
_AUDIT_TABLE = f"{_SCHEMA}.approval_log"
_log = logging.getLogger("approval.callback")
_ICT = timezone(timedelta(hours=7))
_DECISION_STATUS = {"APPROVE": "APPROVED", "REJECT": "REJECTED"}
POLL_INTERVAL_MINUTES = int(os.environ.get("POLL_INTERVAL_MINUTES", "30") or 30)
ALERT_AFTER_MINUTES = int(os.environ.get("ALERT_AFTER_MINUTES", "90") or 90)
_EMAIL_RE = re.compile(r"^[^@\s]{1,128}@[^@\s]{1,128}$")
# เหตุผลที่แสดงในอีเมล [Not Recorded]
_REASON_TH = {
    "NOT_PENDING": "มีผู้ตอบคำขอนี้ไปแล้ว หรือคำขอปิดไปแล้ว",
    "STALE_CARD": "อีเมลฉบับนี้ถูกแทนที่ด้วยฉบับใหม่แล้ว",
    "EXPIRED": "อีเมลฉบับนี้หมดอายุก่อนที่จะกด",
    "NOT_OWNER_OR_ADMIN": "คุณไม่มีสิทธิ์อนุมัติคำขอนี้",
    "UNKNOWN_REQUEST": "ไม่พบคำขอนี้ในระบบ",
    "NO_ROUTING_CONFIG": "ยังไม่ได้ตั้งค่าผู้อนุมัติของบริษัทนี้",
    "INVALID": "ข้อมูลที่ส่งมาจากอีเมลไม่ถูกต้อง",
}
class DecisionProcessingError(Exception):
    """The decision could not be recorded this time (DB error); the next run retries it."""
# ---------------------------------------------------------------------------
# Decision pipeline: authorize, claim, stamp, audit
# ---------------------------------------------------------------------------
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
def _same_email(cfg_upn: str, resp_upn: str) -> bool:
    """Match a responder to one configured person by email (case-insensitive, constant-time).
    Object ids are not used: an approver from another tenant has a different object id (or none)
    in our tenant, so the email is the identity.
    """
    cfg_upn, resp_upn = (cfg_upn or "").strip().lower(), (resp_upn or "").strip().lower()
    # เทียบเป็น bytes: compare_digest กับ str ที่ไม่ใช่ ASCII จะ raise TypeError
    return bool(cfg_upn) and bool(resp_upn) and hmac.compare_digest(
        cfg_upn.encode("utf-8"), resp_upn.encode("utf-8"))
def resolve_role(rule: dict, *, resp_upn: str) -> Tuple[Optional[str], str]:
    """Return (role, acted_on_behalf_of); role is None when the responder is not allowed.
    การ์ดถูกส่งหา owner + admin พร้อมกันตั้งแต่แรก (ใครกดก่อนชนะ) ดังนั้นทั้ง owner และ admin
    กดได้เสมอ. ADMIN ที่กดถือว่ากดแทน owner (acted_on_behalf_of = owner upn).
    """
    if _same_email(rule.get("approver_upn"), resp_upn):
        return "OWNER", ""
    if _same_email(rule.get("admin_upn"), resp_upn):
        return "ADMIN", rule.get("approver_upn") or ""
    return None, ""
def _deny(event: ApprovalDecision, reason: str) -> dict:
    # ไม่ log email/object id ของผู้กด (PII) — พอให้ตามรอยด้วย event/request
    _log.warning("callback denied: reason=%s event_id=%s request_id=%s cycle_id=%s",
                 reason, event.event_id, event.request_id, event.cycle_id)
    return {"status": "UNAUTHORIZED_RESPONDER", "reason": reason,
            "event_id": event.event_id, "request_id": event.request_id}
def process_decision(conn, event: ApprovalDecision) -> dict:
    """Run one validated decision through authz, idempotency claim, status stamp and audit."""
    status_store = ApprovalStatusStore(conn, _STATUS_TABLE)
    audit_store = ApprovalAuditStore(conn, _AUDIT_TABLE)
    # authorize แบบ fail-closed: ไม่รู้ว่าใครมีสิทธิ์ = ไม่ให้ผ่าน
    # scope (source_key/routing_value) อ่านจากแถวการ์ดที่ระบบเก็บเอง ไม่เชื่อค่าที่ส่งมา
    row = status_store.get(event.cycle_id, event.request_id)
    if row is None:
        return _deny(event, "UNKNOWN_REQUEST")
    rule = ConfigStore(conn, _SCHEMA).resolve_routing(
        row.get("source_key") or "", row.get("routing_value") or "")
    if not rule:
        return _deny(event, "NO_ROUTING_CONFIG")
    responder_role, acted_on_behalf_of = resolve_role(rule, resp_upn=event.responded_by)
    if responder_role is None:
        return _deny(event, "NOT_OWNER_OR_ADMIN")
    event = replace(event, responder_role=responder_role,
                    acted_on_behalf_of=acted_on_behalf_of)
    # กันกดซ้ำก่อน ค่อยเปลี่ยนสถานะ ถ้า claim ไม่ผ่านแปลว่าเคยกดมาแล้ว (ValueError = event_id ชนกัน)
    claimed = audit_store.claim(event)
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
        # ผู้เรียกจะลองใหม่ได้ (claim รับ FAILED กลับมาทำต่อ)
        try:
            conn.rollback()
            audit_store.fail(event, type(e).__name__)
        except Exception:  # noqa: BLE001
            pass
        raise DecisionProcessingError(type(e).__name__) from e
    if stamp == "NOT_PENDING" and _already_recorded(
            status_store.get(event.cycle_id, event.request_id), event):
        # retry ของคำตอบที่ถูกบันทึกไปแล้ว (รอบก่อน stamp ผ่านแต่ปิด audit ไม่สำเร็จ)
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
        raise DecisionProcessingError(type(e).__name__) from e
    return {"status": "COMPLETED", "decision": event.decision,
            "event_id": event.event_id, "request_id": event.request_id,
            "cycle_id": event.cycle_id}

# ---------------------------------------------------------------------------
# SharePoint list intake
# ---------------------------------------------------------------------------
def _responded_dt(row: dict) -> Optional[datetime]:
    v = row.get("responded_at") or ""
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(_ICT)
    except ValueError:
        return None
def to_event(row: dict) -> ApprovalDecision:
    """Build and validate the event for one click row. Raises ValueError when it is malformed."""
    if row.get("card_version") is None:
        raise ValueError("card_version must be a number.")
    responded = _responded_dt(row)
    if responded is None:
        raise ValueError("responded_at is missing or not a date.")
    event = ApprovalDecision(
        event_id=row["event_id"], request_id=row["request_id"], cycle_id=row["cycle_id"],
        card_version=int(row["card_version"]), decision=row["action"].upper(),
        responded_by=row["email"], responded_at=responded.isoformat(),
    )
    event.validate()
    return event
def click_rows(rows: List[dict]) -> List[dict]:
    """Click items still to be handled, oldest click first (the first click wins)."""
    todo = [r for r in rows if r["action"] in CLICK_ACTIONS
            and r["process_status"] in ("new", "failed", "recorded")]
    far = datetime.max.replace(tzinfo=_ICT)
    todo.sort(key=lambda r: (_responded_dt(r) or far,
                             int(r["item_id"]) if r["item_id"].isdigit() else 0))
    return todo
def audit_outcome(conn, event_id: str) -> Tuple[str, str]:
    """(processing_status, error_type) of an event already in approval_log, or ("", "")."""
    cur = conn.cursor()
    cur.execute(f"SELECT processing_status, error_type FROM [{_SCHEMA}].[approval_log] WHERE event_id = ?",
                event_id)
    r = cur.fetchone()
    return (r[0] or "", r[1] or "") if r else ("", "")
def decide_outcome(conn, result: dict, event_id: str) -> Tuple[str, str]:
    """Map a process_decision result to (RECORDED | NOT_RECORDED | WAIT, reason)."""
    status = result.get("status", "")
    if status == "COMPLETED":
        return "RECORDED", ""
    if status in ("REJECTED_STAMP", "UNAUTHORIZED_RESPONDER"):
        return "NOT_RECORDED", result.get("reason", "")
    if status == "DUPLICATE_IGNORED":
        # เคยประมวลผลแล้ว (เช่น รอบก่อนเขียน recorded ไม่สำเร็จ) ดูผลจาก audit
        proc, reason = audit_outcome(conn, event_id)
        if proc == "COMPLETED":
            return "RECORDED", ""
        if proc == "IGNORED":
            return "NOT_RECORDED", reason
    return "WAIT", ""
def compose_mail(kind: str, row: dict, reason: str, company: str) -> Tuple[str, str]:
    """Subject and body of a result mail. No employee data, only request, cycle and decision."""
    who = f"{company} ({row['request_id']})" if company else row["request_id"]
    decision = {"approve": "อนุมัติ", "reject": "ปฏิเสธ"}.get(row["action"], row["action"])
    when = _responded_dt(row)
    when_txt = when.strftime("%d/%m/%Y %H:%M") if when else "-"
    if kind == "RECORDED":
        return (f"[Recorded] {row['request_id']} {row['cycle_id']}",
                f"ระบบบันทึกผลการ{decision}ของ {who} รอบ {row['cycle_id']} เรียบร้อยแล้ว\n"
                f"เวลาที่กด: {when_txt}")
    return (f"[Not Recorded] {row['request_id']} {row['cycle_id']}",
            f"ระบบไม่ได้บันทึกผลที่คุณกด ({decision}) สำหรับ {who} รอบ {row['cycle_id']}\n"
            f"เวลาที่กด: {when_txt}\n"
            f"เหตุผล: {_REASON_TH.get(reason, reason or 'ไม่ทราบสาเหตุ')}")
def _age_in_alert_window(row: dict, now: datetime) -> bool:
    """True once, around ALERT_AFTER_MINUTES after the click (window = one poll interval)."""
    t = _responded_dt(row)
    if t is None:
        return False
    age = (now - t).total_seconds() / 60
    return ALERT_AFTER_MINUTES <= age < ALERT_AFTER_MINUTES + POLL_INTERVAL_MINUTES
def process_rows(conn, rows: List[dict], io, *, dry_run: bool = False,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    """Process the click items, then clean up error/no_response items.
    io provides set_status(item_id, status), delete_item(item_id), purge_other_pending(cycle,
    request, version, exclude_ids), send_mail(to, subject, body) -> bool and mail_enabled.
    Returns {"counts": {...}, "alerts": [...]} (alerts have no personal data).
    """
    now = now or datetime.now(_ICT)
    counts: Dict[str, int] = {}
    alerts: List[str] = []
    def bump(k: str) -> None:
        counts[k] = counts.get(k, 0) + 1
    def safe(fn, *a) -> bool:
        try:
            fn(*a)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] {getattr(fn, '__name__', 'op')} ล้ม: {type(exc).__name__}", file=sys.stderr)
            return False
    def company_of(row: dict) -> str:
        try:
            st = ApprovalStatusStore(conn, _STATUS_TABLE).get(row["cycle_id"], row["request_id"])
            return (st or {}).get("company_name") or ""
        except Exception:  # noqa: BLE001
            return ""
    def mail(kind: str, row: dict, reason: str) -> bool:
        """True when the mail was sent, or when mail is not configured (nothing to retry)."""
        if not io.mail_enabled:
            return True
        if not _EMAIL_RE.fullmatch(row["email"] or ""):
            return True  # ไม่มีอีเมลผู้กดที่ใช้ได้ ส่งไม่ได้ ไม่ต้องลองใหม่
        subject, body = compose_mail(kind, row, reason, company_of(row))
        return bool(io.send_mail(row["email"], subject, body))
    for row in click_rows(rows):
        iid = row["item_id"]
        if dry_run:
            print(f"[DRY-RUN] item {iid}: event={row['event_id']} {row['action']} "
                  f"v{row['card_version']} status={row['process_status']} (ไม่เขียน DB/List/อีเมล)")
            bump("DRY_RUN")
            continue
        was_recorded = row["process_status"] == "recorded"
        if was_recorded:
            outcome, reason = "RECORDED", ""
        else:
            try:
                event = to_event(row)
            except ValueError as exc:
                outcome, reason = "NOT_RECORDED", "INVALID"
                alerts.append(f"แถว {row['event_id'] or iid}: ข้อมูลไม่ถูกต้อง ({type(exc).__name__})")
            else:
                try:
                    result = process_decision(conn, event)
                    outcome, reason = decide_outcome(conn, result, event.event_id)
                except ValueError:  # event_id ชนกัน (ข้อมูลต่างกัน)
                    outcome, reason = "NOT_RECORDED", "INVALID"
                    alerts.append(f"แถว {row['event_id']}: event_id ชนกัน")
                except Exception as exc:  # noqa: BLE001 — แถวเดียวล้มต้องไม่หยุดทั้งงาน
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    print(f"[RETRY] item {iid}: {type(exc).__name__} — ลองใหม่รอบหน้า", file=sys.stderr)
                    safe(io.set_status, iid, "failed")
                    bump("RETRY")
                    if _age_in_alert_window(row, now):
                        alerts.append(f"แถว {row['event_id']}: บันทึกผลลง DB ไม่สำเร็จมาประมาณ "
                                      f"{ALERT_AFTER_MINUTES} นาที ({type(exc).__name__})")
                    continue
        if outcome == "RECORDED":
            if not was_recorded:
                safe(io.set_status, iid, "recorded")
            safe(io.purge_other_pending, row["cycle_id"], row["request_id"],
                 row["card_version"], [iid])
            if mail("RECORDED", row, ""):
                safe(io.delete_item, iid)
                bump("RECORDED")
            else:
                bump("MAIL_RETRY")  # item ค้างเป็น recorded รอบหน้าส่งอีเมลใหม่
                if _age_in_alert_window(row, now):
                    alerts.append(f"แถว {row['event_id']}: บันทึกแล้วแต่ส่งอีเมล [Recorded] ไม่สำเร็จ")
        elif outcome == "NOT_RECORDED":
            if not mail("NOT_RECORDED", row, reason):
                alerts.append(f"แถว {row['event_id']}: ส่งอีเมล [Not Recorded] ({reason}) ไม่สำเร็จ")
            safe(io.delete_item, iid)
            bump("NOT_RECORDED")
            print(f"item {iid}: not recorded ({reason})")
        else:
            bump("WAIT")  # audit ยังประมวลผลอยู่ ไม่แตะ item
    # เก็บกวาด: error ต้องแจ้งผู้ดูแล, error/no_response ลบทิ้ง (pending ปล่อยไว้)
    for row in rows:
        if row["action"] == "error":
            alerts.append(f"แถว {row['event_id'] or row['item_id']}: PA ส่งอีเมลอนุมัติไม่สำเร็จ "
                          f"({row['request_id']} {row['cycle_id']} v{row['card_version']})")
        if row["action"] in ("error", "no_response"):
            if dry_run:
                print(f"[DRY-RUN] item {row['item_id']}: {row['action']} จะถูกลบ")
            elif safe(io.delete_item, row["item_id"]):
                bump("CLEANED")
    return {"counts": counts, "alerts": alerts}
# ---------------------------------------------------------------------------
# Run control
# ---------------------------------------------------------------------------
_LOCK_PATH = Path(tempfile.gettempdir()) / "approval_callback.lock"
_LOCK_STALE_SECONDS = 30 * 60
@contextmanager
def pass_lock(wait_seconds: int = 0) -> Iterator[bool]:
    """One pass at a time (the 30-minute task, the expire job and the close job can overlap)."""
    deadline = time.time() + wait_seconds
    acquired = False
    while True:
        try:
            fd = os.open(str(_LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                if time.time() - _LOCK_PATH.stat().st_mtime > _LOCK_STALE_SECONDS:
                    _LOCK_PATH.unlink()  # lock ค้างจาก process ที่ตาย
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                break
            time.sleep(5)
    try:
        yield acquired
    finally:
        if acquired:
            try:
                _LOCK_PATH.unlink()
            except OSError:
                pass
def previous_cycle(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(_ICT)
    prev = now.replace(day=1) - timedelta(days=1)
    return f"{prev.year:04d}-{prev.month:02d}"
def _send_alerts(client: ApprovalListClient, alerts: List[str]) -> None:
    if not alerts:
        return
    for a in alerts:
        print(f"[ALERT] {a}", file=sys.stderr)
    if client.mail_enabled and client.admin_email:
        body = "ระบบรับผลอนุมัติ (callback) พบปัญหา:\n" + "\n".join(f"- {a}" for a in alerts)
        if not client.send_mail(client.admin_email, "[Approval Alert] ต้องตรวจสอบ", body):
            print("[WARN] ส่งอีเมลแจ้งผู้ดูแลไม่สำเร็จ", file=sys.stderr)
def run_pass(*, dry_run: bool = False, close_cycle: Optional[str] = None,
             lock_wait_seconds: int = 0) -> int:
    """One full pass over the list. Used by the 30-minute task, the close job and expire_and_resend."""
    if not graph_available():
        print("[SKIP] ยังไม่ได้ตั้ง SP_* (Graph app-only) ใน .env — ไม่อ่าน list")
        return 0
    with pass_lock(lock_wait_seconds) as ok:
        if not ok:
            print("[SKIP] มีอีกรอบกำลังทำงานอยู่ — ข้ามรอบนี้")
            return 0
        try:
            client = ApprovalListClient()
            rows = client.read_rows()
        except Exception as exc:  # noqa: BLE001
            print(f"[ERROR] อ่าน list ไม่ได้: {type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"รอประมวลผล: {len(click_rows(rows))} แถว (ทั้ง list {len(rows)})")
        conn = None
        counts: Dict[str, int] = {}
        alerts: List[str] = []
        try:
            if rows and not dry_run:
                from _db import connect
                conn = connect()
            if rows:
                res = process_rows(conn, rows, client, dry_run=dry_run)
                counts, alerts = res["counts"], res["alerts"]
            if close_cycle:
                left = [r for r in client.read_rows() if r["cycle_id"] == close_cycle]
                unrecorded = [r for r in left if r["action"] in CLICK_ACTIONS]
                if unrecorded:
                    alerts.append(f"ปิดรอบ {close_cycle}: ยังมีผลกดที่บันทึกไม่ได้ {len(unrecorded)} แถว (ถูกลบ)")
                if dry_run:
                    print(f"[DRY-RUN] ปิดรอบ {close_cycle}: จะลบ {len(left)} แถว")
                else:
                    counts["CLOSE_DELETED"] = client.purge(cycle_id=close_cycle)
        finally:
            if conn is not None:
                conn.close()
        if not dry_run:
            _send_alerts(client, alerts)
        print("สรุป: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "ไม่มีงาน"))
        return 1 if counts.get("RETRY") else 0
def main() -> int:
    ap = argparse.ArgumentParser(description="อ่านผลอนุมัติจาก SharePoint list แล้วบันทึกลง DB")
    ap.add_argument("--dry-run", action="store_true", help="แสดงรายการที่รอ ไม่เขียน DB/List/ไม่ส่งอีเมล")
    ap.add_argument("--close-cycle", metavar="YYYY-MM|auto",
                    help="ปิดรอบ: ประมวลผลก่อน แล้วลบ item ที่ค้างของรอบนั้นทั้งหมด (auto = เดือนก่อนหน้า)")
    args = ap.parse_args()
    close = None
    if args.close_cycle:
        close = previous_cycle() if args.close_cycle == "auto" else args.close_cycle
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", close):
            print("[ERROR] --close-cycle ต้องเป็น YYYY-MM หรือ auto", file=sys.stderr)
            return 2
    return run_pass(dry_run=args.dry_run, close_cycle=close, lock_wait_seconds=120 if close else 0)
if __name__ == "__main__":
    raise SystemExit(main())
