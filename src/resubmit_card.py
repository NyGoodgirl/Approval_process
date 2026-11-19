"""Send a new card for a company whose card of the cycle ended REJECTED or EXPIRED.

Used by an administrator after the owner rejected (usually because the data in hr was
wrong and has since been fixed and reloaded) or after a card lapsed at the month cut-off.
Nothing resubmits automatically: a rejection means the data needs a look first.

What it does, for one (source, company, cycle):
  - the card must be REJECTED or EXPIRED (PENDING is handled by expire_and_resend,
    APPROVED cards are final)
  - goes through send_card with card_version + 1, so it is exactly like any other send:
    a fresh snapshot of hr is taken now, the Excel file is exported again, and the card
    goes to the owner and the admin
  - the row is overwritten only if it is still at the status/version that was read, so a
    concurrent change is never lost (RaceLostError -> nothing written)

After the new card is approved, load it with scan_unified for the same cycle. If the
monthly snapshot of that cycle already exists, rebuild it with snapshot_unified --overwrite.

Run:
  py src/resubmit_card.py --source-key SAP_0750 --routing-value 0750 --cycle 2026-11 --dry-run
  py src/resubmit_card.py --source-key SAP_0750 --routing-value 0750 --cycle 2026-11
  py src/resubmit_card.py ... --no-send     # do the DB work but do not call Power Automate (tests)
Exit code: 0 sent (or planned), 1 refused / lost a race, 2 error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
from approval_store import (  # noqa: E402
    STATUS_EXPIRED, STATUS_REJECTED, ApprovalStatusStore, RaceLostError)
from send_card import build_request_id, send_card  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"
_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
RESUBMITTABLE = (STATUS_REJECTED, STATUS_EXPIRED)


def resubmit_card(*, source_key: str, routing_value: str, cycle_id: str,
                  plan_only: bool = False, no_send: bool = False,
                  expiry_hours: int = 24) -> Dict[str, Any]:
    """Resubmit one finished card. Returns a result dict with status RESUBMITTED / PLANNED /
    NOT_FOUND / NOT_RESUBMITTABLE / RACE_LOST."""
    if not _CYCLE_RE.fullmatch(cycle_id or ""):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    request_id = build_request_id(source_key, routing_value)
    conn = connect()
    try:
        current = ApprovalStatusStore(conn, _STATUS_TABLE).get(cycle_id, request_id)
    finally:
        conn.close()
    base = {"cycle_id": cycle_id, "request_id": request_id}
    if current is None:
        return {**base, "status": "NOT_FOUND",
                "note": "ไม่มีการ์ดของรอบนี้ (ใช้ send_monthly / send_card ส่งใบแรก)"}
    status, cv = current["status"], int(current["card_version"])
    if status not in RESUBMITTABLE:
        return {**base, "status": "NOT_RESUBMITTABLE", "current_status": status,
                "current_card_version": cv,
                "note": "ส่งใหม่ได้เฉพาะการ์ดที่ REJECTED หรือ EXPIRED"}
    if plan_only:
        return {**base, "status": "PLANNED", "from_status": status,
                "from_card_version": cv, "new_card_version": cv + 1}
    try:
        res = send_card(
            source_key=source_key, routing_value=routing_value, cycle_id=cycle_id,
            request_id=request_id, expiry_hours=expiry_hours, dry_run=no_send,
            card_version=cv + 1, expected_card_version=cv, expected_status=status)
    except RaceLostError:
        return {**base, "status": "RACE_LOST", "from_status": status, "from_card_version": cv,
                "note": "การ์ดเปลี่ยนไประหว่างทาง ไม่ได้เขียนทับ"}
    return {**base, "status": "RESUBMITTED", "from_status": status, "from_card_version": cv,
            "card_version": res.get("card_version"), "record_count": res.get("record_count"),
            "sent_to": res.get("sent_to"), "no_send": no_send}


def main() -> int:
    ap = argparse.ArgumentParser(description="ส่งการ์ดใหม่ให้บริษัทที่การ์ดของรอบถูก REJECT หรือ EXPIRED")
    ap.add_argument("--source-key", required=True)
    ap.add_argument("--routing-value", required=True, help="รหัสบริษัท")
    ap.add_argument("--cycle", required=True, help="YYYY-MM ของการ์ดเดิม")
    ap.add_argument("--expiry-hours", type=int, default=24)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="ดูแผนเท่านั้น ไม่แก้ DB ไม่ส่งอะไร")
    g.add_argument("--no-send", action="store_true",
                   help="ทำกับ DB จริง (snapshot ใหม่ + การ์ด PENDING) แต่ไม่ยิง Power Automate — ทดสอบเท่านั้น")
    a = ap.parse_args()
    try:
        r = resubmit_card(source_key=a.source_key, routing_value=a.routing_value, cycle_id=a.cycle,
                          plan_only=a.dry_run, no_send=a.no_send, expiry_hours=a.expiry_hours)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[FATAL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0 if r["status"] in ("RESUBMITTED", "PLANNED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
