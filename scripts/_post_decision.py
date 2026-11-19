"""Post one approval decision to the local callback server, like the Power Automate flow does.

  py scripts/_post_decision.py REQUEST_ID CYCLE APPROVE|REJECT [--responder EMAIL] [--no-token]
        [--bad-token] [--event-id ID] [--card-version N]
Prints the HTTP status and the JSON body. event_id defaults to the one stored for the card.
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
from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")
from _db import connect

ap = argparse.ArgumentParser()
ap.add_argument("request_id"); ap.add_argument("cycle"); ap.add_argument("decision")
ap.add_argument("--responder", default=None)
ap.add_argument("--no-token", action="store_true"); ap.add_argument("--bad-token", action="store_true")
ap.add_argument("--event-id", default=None); ap.add_argument("--card-version", type=int, default=None)
ap.add_argument("--url", default="http://127.0.0.1:18765/approval/callback")
a = ap.parse_args()

conn = connect(); cur = conn.cursor()
cur.execute("SELECT event_id, card_version, source_key, routing_value, waiting FROM approval.approval_status "
            "WHERE cycle_id=? AND request_id=?", a.cycle, a.request_id)
row = cur.fetchone(); conn.close()
if row is None:
    raise SystemExit("no such card")
event_id = a.event_id or row[0]
payload = {
    "decision": a.decision, "event_id": event_id, "cycle_id": a.cycle, "request_id": a.request_id,
    "card_version": a.card_version or row[1], "responder_email": a.responder or row[4],
    "responder_object_id": "", "source_key": row[2], "routing_value": row[3],
}
headers = {"Content-Type": "application/json"}
if not a.no_token:
    headers["Authorization"] = "Bearer " + ("wrong-token" if a.bad_token else os.environ["CALLBACK_TOKEN"].strip())
req = urllib.request.Request(a.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        print(r.status, r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode())
