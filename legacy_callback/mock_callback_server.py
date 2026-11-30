"""Sandbox mock callback server — จำลองฝั่ง "รับผล" ของ Flow A2 (MSC) โดยไม่ต่อ DB.

ทำไมต้องมี: callback_app.py ตัวจริงต่อ Azure SQL ตรง ๆ (pyodbc) ซึ่งเครื่อง macOS นี้
ไม่มี ODBC driver -> รันไม่ได้. sandbox นี้พิสูจน์ "เส้นทางขากลับ" ของวงจร cross-tenant
(การ์ด -> Approve/Reject -> ผลเด้งกลับ Flow) โดยใช้ logic จริงของโปรเจคเท่าที่ไม่พึ่ง DB:

  1. auth     : ตรวจ Bearer token (CALLBACK_TOKEN) — logic เดียวกับ callback_app._check_auth
  2. validate : ApprovalDecision.validate() — โค้ด "ตัวจริง" จาก src/audit_store.py
  3. stamp    : จำลอง mark_decision ด้วย in-memory store + ไฟล์ log (แทนการเขียน Azure SQL)
                - latest-card guard  : card_version ต้อง >= version ล่าสุดของ request
                - idempotency guard  : event_id ซ้ำ -> DUPLICATE_IGNORED
  4. ตอบ JSON รูปแบบเดียวกับ callback_app จริง: COMPLETED / REJECTED_STAMP / DUPLICATE_IGNORED

ไม่ใช้ FastAPI/uvicorn (เครื่องนี้ไม่มี) — ใช้ http.server ใน stdlib ล้วน รันได้ทันที.

รัน:
  python3 legacy_callback/mock_callback_server.py                 # พอร์ต 8080, อ่าน CALLBACK_TOKEN จาก .env
  python3 legacy_callback/mock_callback_server.py --port 9000
  python3 legacy_callback/mock_callback_server.py --no-auth       # ข้ามตรวจ Bearer (debug)

endpoints:
  GET  /health            -> {"status":"ok"}
  POST /approval/callback -> รับผล approve/reject (เหมือน PA ยิงกลับ)
  GET  /log               -> ดู decision ทั้งหมดที่รับมา (อ่านจากไฟล์ log)
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

# logic validate "ตัวจริง" จากโปรเจค (ไม่พึ่ง DB/pyodbc)
from audit_store import ApprovalDecision  # noqa: E402

_LOG_PATH = _ROOT / "sandbox" / "callback_received.log.jsonl"


def _load_env_value(key: str) -> str:
    """อ่านค่า 1 ตัวจาก .env ตรง ๆ (ไม่พึ่ง python-dotenv)."""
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


_ICT = timezone(timedelta(hours=7))


def _now_iso() -> str:
    # เวลาไทย (ICT) ให้ตรงกับ callback_app จริง
    return datetime.now(_ICT).isoformat()


class _StampStore:
    """จำลอง ApprovalStatusStore.mark_decision + audit idempotency (in-memory + file log).

    ไม่ใช่ DB จริง แต่คง "พฤติกรรมตัดสินใจ" เดียวกับ callback_app:
      - event_id ที่เคยประมวลผลแล้ว -> DUPLICATE_IGNORED
      - card_version เก่ากว่า version ล่าสุดของ request -> REJECTED_STAMP (STALE_CARD)
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen_events: Dict[str, str] = {}          # event_id -> decision
        self._latest_version: Dict[str, int] = {}       # request_id -> max card_version

    def stamp(self, event: ApprovalDecision) -> Tuple[str, Optional[str]]:
        """คืน (status, reason). status ∈ COMPLETED | DUPLICATE_IGNORED | REJECTED_STAMP."""
        with self._lock:
            if event.event_id in self._seen_events:
                return "DUPLICATE_IGNORED", None

            latest = self._latest_version.get(event.request_id, 0)
            if event.card_version < latest:
                return "REJECTED_STAMP", f"STALE_CARD (got v{event.card_version}, latest v{latest})"

            self._latest_version[event.request_id] = max(latest, event.card_version)
            self._seen_events[event.event_id] = event.decision
            return "COMPLETED", None


_STORE = _StampStore()


def _append_log(entry: Dict[str, Any]) -> None:
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _make_handler(callback_token: str, check_auth: bool):
    expected_auth = f"Bearer {callback_token}" if callback_token else ""

    class Handler(BaseHTTPRequestHandler):
        server_version = "SandboxCallback/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:  # ปิด log รก ๆ ของ stdlib
            pass

        def _send_json(self, code: int, obj: Dict[str, Any]) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok"})
                return
            if self.path == "/log":
                if not _LOG_PATH.exists():
                    self._send_json(200, {"count": 0, "entries": []})
                    return
                lines = _LOG_PATH.read_text(encoding="utf-8").splitlines()
                entries = [json.loads(ln) for ln in lines if ln.strip()]
                self._send_json(200, {"count": len(entries), "entries": entries})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/approval/callback":
                self._send_json(404, {"error": "not found"})
                return

            # 1) auth — เหมือน callback_app._check_auth
            if check_auth and expected_auth:
                got = self.headers.get("Authorization", "")
                if got != expected_auth:
                    self._log_and_print("UNAUTHORIZED", {"path": self.path})
                    self._send_json(401, {"status": "UNAUTHORIZED", "detail": "bad bearer token"})
                    return

            # อ่าน body
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"status": "BAD_JSON"})
                return

            # 2) validate — ใช้ ApprovalDecision จริง
            decision = str(payload.get("decision", "")).upper()
            event = ApprovalDecision(
                event_id=str(payload.get("event_id", "")),
                request_id=str(payload.get("request_id", "")),
                cycle_id=str(payload.get("cycle_id", "")),
                card_version=int(payload.get("card_version", 0) or 0),
                decision=decision,
                responded_by=str(payload.get("responder_email", "")),
                responded_at=_now_iso(),
                source_key=str(payload.get("source_key", "")),
                routing_value=str(payload.get("routing_value", "")),
                responder_object_id=str(payload.get("responder_object_id", "")),
            )
            try:
                event.validate()
            except Exception as e:  # noqa: BLE001
                result = {"status": "INVALID_PAYLOAD", "detail": f"{type(e).__name__}: {e}"}
                self._log_and_print("INVALID_PAYLOAD", result)
                self._send_json(400, result)
                return

            # 3) stamp (จำลอง) — latest-card + idempotency guard
            status, reason = _STORE.stamp(event)
            if status == "DUPLICATE_IGNORED":
                result = {"status": "DUPLICATE_IGNORED", "event_id": event.event_id,
                          "request_id": event.request_id}
            elif status == "REJECTED_STAMP":
                result = {"status": "REJECTED_STAMP", "reason": reason,
                          "event_id": event.event_id, "request_id": event.request_id,
                          "cycle_id": event.cycle_id, "card_version": event.card_version}
            else:
                result = {"status": "COMPLETED", "decision": event.decision,
                          "event_id": event.event_id, "request_id": event.request_id,
                          "cycle_id": event.cycle_id}

            self._log_and_print(status, {
                "received_at": _now_iso(),
                "decision": event.decision,
                "responder_email": event.responded_by,
                "event_id": event.event_id,
                "request_id": event.request_id,
                "cycle_id": event.cycle_id,
                "card_version": event.card_version,
                "result_status": status,
                "reason": reason,
            })
            self._send_json(200, result)

        def _log_and_print(self, tag: str, entry: Dict[str, Any]) -> None:
            _append_log(entry)
            who = entry.get("responder_email", "-")
            dec = entry.get("decision", "-")
            print(f"[{_now_iso()}] {tag:<18} decision={dec:<7} by={who} "
                  f"request={entry.get('request_id','-')} event={entry.get('event_id','-')}")

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(description="Sandbox mock callback server (ไม่ต่อ DB)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--no-auth", action="store_true", help="ข้ามตรวจ Bearer (debug)")
    args = ap.parse_args()

    token = _load_env_value("CALLBACK_TOKEN")
    check_auth = not args.no_auth

    handler = _make_handler(token, check_auth)
    httpd = ThreadingHTTPServer((args.host, args.port), handler)

    print("=" * 68)
    print(" Sandbox Mock Callback Server (Flow A2 — รับผล approve/reject)")
    print("=" * 68)
    print(f" listen        : http://{args.host}:{args.port}")
    print(f" callback POST : http://{args.host}:{args.port}/approval/callback")
    print(f" health GET    : http://{args.host}:{args.port}/health")
    print(f" view log GET  : http://{args.host}:{args.port}/log")
    if check_auth and token:
        print(" auth          : Bearer required (CALLBACK_TOKEN from .env)")
    elif check_auth and not token:
        print(" auth          : CALLBACK_TOKEN ว่างใน .env -> ข้าม auth อัตโนมัติ (dev)")
    else:
        print(" auth          : DISABLED (--no-auth)")
    print(f" log file      : {_LOG_PATH}")
    print(" Ctrl+C เพื่อปิด")
    print("=" * 68)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nปิด server แล้ว")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
