"""Post an approval decision to a locally running callback_app (simulates the Teams button).

Takes the event_id of the current card from approval_status, so no id has to be typed.
Token comes from .env (CALLBACK_TOKEN) and is never printed.

  py legacy_callback/_post_callback.py --source-key NON_SAP_UPPC --company 6590 --cycle 2026-11 \
      --responder owner@example.com --decision APPROVE [--url http://127.0.0.1:8099/approval/callback]
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
from _db import connect  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--source-key", required=True)
ap.add_argument("--company", required=True)
ap.add_argument("--cycle", required=True)
ap.add_argument("--responder", required=True)
ap.add_argument("--decision", choices=("APPROVE", "REJECT"), default="APPROVE")
ap.add_argument("--url", default="http://127.0.0.1:8099/approval/callback")
a = ap.parse_args()

conn = connect()
cur = conn.cursor()
cur.execute("SELECT request_id, event_id, card_version FROM approval.approval_status "
            "WHERE cycle_id = ? AND source_key = ? AND routing_value = ?",
            a.cycle, a.source_key, a.company)
row = cur.fetchone()
conn.close()
if row is None:
    raise SystemExit("no card found for this source/company/cycle")
request_id, event_id, card_version = row

body = {"decision": a.decision, "event_id": event_id, "cycle_id": a.cycle,
        "request_id": request_id, "card_version": int(card_version),
        "responder_email": a.responder, "responder_object_id": "", "comment": "",
        "context_json": "{}", "source_key": a.source_key, "routing_value": a.company}
headers = {"Content-Type": "application/json; charset=utf-8",
           "Authorization": f"Bearer {os.environ.get('CALLBACK_TOKEN', '').strip()}"}
req = urllib.request.Request(a.url, data=json.dumps(body).encode("utf-8"), method="POST", headers=headers)
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        print(f"HTTP {r.status}: {r.read().decode('utf-8')}")
except urllib.error.HTTPError as e:
    print(f"HTTP {e.code}: {e.read().decode('utf-8')}")
