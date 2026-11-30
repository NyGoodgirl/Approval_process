"""Access to the SharePoint list "ApprovalLog" (Microsoft Graph, app-only) and mail sending.
Power Automate writes one item per card recipient: action=pending when the card goes out, then
approve or reject (with responded_at and responder_email) when the recipient clicks. Python
(callback_app.py) reads those items, records the result in the DB, sends the result e-mail, and
deletes the items. send_card.py deletes the items of an older card before it sends a new one.
Columns written by Power Automate:
  event_id, request_id, cycle_id, card_version, action, responded_at, responder_email
Column written by Python:
  process_status: new (default), recorded (saved in the DB, e-mail/delete still to do), failed
"""
from __future__ import annotations
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote
_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))
try:  # โหลด .env ก่อน อ่าน env ตอน import
    from dotenv import load_dotenv
    load_dotenv(_SRC.parent / ".env")
except ImportError:  # pragma: no cover
    pass
from sync_routing_from_sharepoint import _GRAPH, Graph  # noqa: E402
DEFAULT_LIST = "ApprovalLog"
COL_EVENT, COL_REQUEST, COL_CYCLE = "event_id", "request_id", "cycle_id"
COL_VERSION, COL_ACTION, COL_RESPONDED_AT = "card_version", "action", "responded_at"
COL_EMAIL, COL_STATUS = "responder_email", "process_status"
CLICK_ACTIONS = ("approve", "reject")
def _s(v: Any) -> str:
    return str(v).strip() if v is not None else ""
def list_name() -> str:
    return os.environ.get("SP_RESULT_LIST", DEFAULT_LIST).strip() or DEFAULT_LIST
def graph_available() -> bool:
    """True when Graph app-only settings for SharePoint are present in the environment."""
    return bool(os.environ.get("SP_CLIENT_ID", "").strip() and os.environ.get("SP_CLIENT_SECRET", "").strip()
                and os.environ.get("SP_SITE_URL", "").strip() and os.environ.get("SP_TENANT", "").strip())
def parse_item(it: dict) -> dict:
    f = it.get("fields", {})
    try:
        version: Optional[int] = int(float(f.get(COL_VERSION)))
    except (TypeError, ValueError):
        version = None
    return {
        "item_id": str(it.get("id")),
        "event_id": _s(f.get(COL_EVENT)),
        "request_id": _s(f.get(COL_REQUEST)),
        "cycle_id": _s(f.get(COL_CYCLE)),
        "card_version": version,
        "action": _s(f.get(COL_ACTION)).lower(),
        "responded_at": _s(f.get(COL_RESPONDED_AT)),
        "email": _s(f.get(COL_EMAIL)).lower(),
        "process_status": _s(f.get(COL_STATUS)).lower() or "new",
    }
class ApprovalListClient(Graph):
    """Read, update and delete items of the ApprovalLog list, and send mail through Graph."""
    def __init__(self, name: Optional[str] = None) -> None:
        super().__init__()
        self.list_name = name or list_name()
        self.mail_sender = os.environ.get("MAIL_SENDER", "").strip()
        self.admin_email = os.environ.get("ADMIN_ALERT_EMAIL", "").strip()
    @property
    def mail_enabled(self) -> bool:
        return bool(self.mail_sender)
    def _items_url(self) -> str:
        return f"{_GRAPH}/sites/{self.site_id}/lists/{quote(self.list_name)}/items"
    def read_rows(self) -> List[dict]:
        return [parse_item(it) for it in self.list_items(self.list_name)]
    def set_status(self, item_id: str, status: str) -> None:
        r = self._requests.patch(f"{self._items_url()}/{quote(str(item_id))}/fields",
                                 headers=self._h, timeout=30, json={COL_STATUS: status})
        r.raise_for_status()
    def delete_item(self, item_id: str) -> None:
        r = self._requests.delete(f"{self._items_url()}/{quote(str(item_id))}",
                                  headers=self._h, timeout=30)
        if r.status_code != 404:  # 404 = ลบไปแล้ว ถือว่าสำเร็จ
            r.raise_for_status()
    def purge(self, *, cycle_id: str, request_id: Optional[str] = None,
              below_version: Optional[int] = None, actions: Optional[Iterable[str]] = None,
              exclude_ids: Iterable[str] = ()) -> int:
        """Delete items of a cycle (optionally one request, versions below N, given actions)."""
        wanted = set(actions) if actions is not None else None
        skip = set(exclude_ids)
        deleted = 0
        for r in self.read_rows():
            if r["cycle_id"] != cycle_id or r["item_id"] in skip:
                continue
            if request_id is not None and r["request_id"] != request_id:
                continue
            if below_version is not None and not (r["card_version"] is not None
                                                  and r["card_version"] < below_version):
                continue
            if wanted is not None and r["action"] not in wanted:
                continue
            self.delete_item(r["item_id"])
            deleted += 1
        return deleted
    def purge_other_pending(self, cycle_id: str, request_id: str, card_version: int,
                            exclude_ids: Iterable[str] = ()) -> int:
        """Delete the other recipient's items of the same card that are not clicked yet.
        Clicked items (approve/reject) stay: they are processed on their own and answered
        with [Not Recorded].
        """
        n = 0
        for r in self.read_rows():
            if (r["cycle_id"] == cycle_id and r["request_id"] == request_id
                    and r["card_version"] == card_version and r["item_id"] not in set(exclude_ids)
                    and r["action"] not in CLICK_ACTIONS):
                self.delete_item(r["item_id"])
                n += 1
        return n
    def send_mail(self, to: str, subject: str, body: str) -> bool:
        """Send a plain-text mail from MAIL_SENDER. Returns False when it could not be sent."""
        if not self.mail_enabled or not to:
            return False
        payload = {"message": {"subject": subject,
                               "body": {"contentType": "Text", "content": body},
                               "toRecipients": [{"emailAddress": {"address": to}}]},
                   "saveToSentItems": False}
        try:
            r = self._requests.post(f"{_GRAPH}/users/{quote(self.mail_sender)}/sendMail",
                                    headers=self._h, json=payload, timeout=30)
            return r.status_code == 202
        except Exception:  # noqa: BLE001
            return False
