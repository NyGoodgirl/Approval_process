"""probe_callback — ยิง callback 1 ครั้งไปยัง URL ที่กำหนด แล้วสรุปผล + พิมพ์ curl ที่ Flow B ต้องใช้.

ใช้ไต่ "test ladder" จาก A ในเครื่อง -> B จริง ทีละชั้น โดยเปลี่ยนแค่ --url:

  ชั้น 0 (localhost):
    python3 legacy_callback/probe_callback.py --url http://localhost:8080/approval/callback

  ชั้น 1 (A expose ออกเน็ต — ทดสอบจาก public URL):
    python3 legacy_callback/probe_callback.py --url https://<tunnel-host>/approval/callback

  ชั้น 2 (เอา curl ที่พิมพ์ออกมา ไปวางใน Flow B ฝั่ง SCG เป็น action HTTP):
    python3 legacy_callback/probe_callback.py --url https://<tunnel-host>/approval/callback --print-curl

เทียบกับ simulate_scg_approve.py: ตัวนั้นจำลอง "สร้างการ์ด + กดปุ่ม" ครบ flow ในเครื่อง.
ตัวนี้เบากว่า — โฟกัส "รอยต่อ network + auth" ของ endpoint ปลายทาง (ชั้น 1/2) และ
พ่น curl ที่พร้อมเอาไปแปะใน Power Automate (action HTTP ของ Flow B).
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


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


def _build_body(decision: str, event_id: str) -> dict:
    return {
        "decision": decision,
        "event_id": event_id,
        "cycle_id": "2026-11",
        "request_id": "PROBE-SCG",
        "card_version": 1,
        "responder_email": "natthawu@scg.com",
        "responder_object_id": "scg-sandbox-oid-0001",
        "comment": "probe from cross-tenant test ladder",
        "context_json": "{}",
        "source_key": "HR_POSITION",
        "routing_value": "1000",
        "approval_type": "HR",
    }


def _print_curl(url: str, token: str, body: dict) -> None:
    auth = f"  -H 'Authorization: Bearer {token}' \\\n" if token else ""
    payload = json.dumps(body, ensure_ascii=True)
    print("\n# ---- curl ที่ Flow B (SCG) ต้องยิงกลับ A (วางใน action HTTP ของ Power Automate) ----")
    print(f"curl -X POST '{url}' \\\n"
          f"  -H 'Content-Type: application/json; charset=utf-8' \\\n"
          f"{auth}"
          f"  -d '{payload}'")
    print("# --------------------------------------------------------------------------------\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="ยิง callback ทดสอบ 1 ครั้ง + พิมพ์ curl สำหรับ Flow B")
    ap.add_argument("--url", required=True, help="callback URL (localhost หรือ public tunnel)")
    ap.add_argument("--decision", choices=["APPROVE", "REJECT"], default="APPROVE")
    ap.add_argument("--no-token", action="store_true", help="ไม่แนบ Bearer (ทดสอบว่า endpoint บังคับ auth)")
    ap.add_argument("--print-curl", action="store_true", help="พิมพ์ curl สำหรับ Flow B แล้วไม่ยิงจริง")
    ap.add_argument("--timeout", type=int, default=15)
    args = ap.parse_args()

    token = "" if args.no_token else _load_env_value("CALLBACK_TOKEN")
    body = _build_body(args.decision, str(uuid.uuid4()))

    if args.print_curl:
        _print_curl(args.url, token, body)
        return 0

    print(f"[{datetime.now(timezone(timedelta(hours=7))).isoformat()}] ยิง {args.decision} -> {args.url}")
    print(f"  auth: {'Bearer (จาก .env)' if token else 'ไม่มี (--no-token)'}")

    data = json.dumps(body, ensure_ascii=True).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(args.url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            print(f"  ✅ HTTP {resp.status}: {resp.read().decode('utf-8')}")
            print("  => endpoint เข้าถึงได้ + auth ผ่าน + logic ตอบกลับถูกต้อง")
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8")
        if err.code == 401:
            print(f"  🔒 HTTP 401: {detail}")
            print("  => endpoint เข้าถึงได้ แต่ auth ไม่ผ่าน (ถ้าตั้งใจ --no-token = ถูกต้องแล้ว)")
        else:
            print(f"  ⚠️  HTTP {err.code}: {detail}")
        return 1
    except urllib.error.URLError as err:
        print(f"  ❌ เชื่อมต่อไม่ได้: {err}")
        print("  => เช็ก: server เปิดอยู่ไหม / tunnel ยังทำงานไหม / URL ถูกไหม / firewall")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
