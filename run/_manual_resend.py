"""Manual resend of a still-PENDING card (operator tool).

Use when a card is PENDING but the owner never got it (lost in Teams, wrong
recipient, etc.) and you want to push a fresh one without waiting for the
expire job. This is NOT resubmit: resubmit is for finished cards
(REJECTED/EXPIRED); this bumps a live PENDING card.

Safe by construction:
  - bump_for_manual_resend does a conditional UPDATE guarded on
    status=PENDING + matching card_version (atomic). If the card was just
    approved/expired/bumped, the resend is refused and nothing changes --
    it never races a decision in flight.
  - the fresh card goes through send_card, so it gets a NEW event_id and
    card_version+1, exactly like any other resend.

Run:
  py run/_manual_resend.py --cycle 2026-11 --request SAP_0250:0250 --dry-run    # plan only
  py run/_manual_resend.py --cycle 2026-11 --request SAP_0250:0250 [--expiry-hours 24]
  py run/_manual_resend.py ... --no-send    # testing: bump + register, no Power Automate call
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
from send_card import send_card  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Manual resend การ์ดที่ยัง PENDING (operator) — bump atomic + ส่งใบใหม่")
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2026-11")
    ap.add_argument("--request", required=True, help="request_id เช่น HR_POSITION:1000")
    ap.add_argument("--expiry-hours", type=int, default=24,
                    help="อายุการ์ดใบใหม่ (ชม.) default 24")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="ดูแผนเท่านั้น ไม่เขียน DB ไม่ส่งอะไร")
    mode.add_argument("--no-send", action="store_true",
                      help="ทดสอบ: bump + บันทึกการ์ดใหม่จริง แต่ไม่ยิง Power Automate")
    args = ap.parse_args()
    plan = args.dry_run or os.environ.get("DRY_RUN", "").strip() == "1"
    dry = args.no_send

    conn = connect()
    try:
        store = ApprovalStatusStore(conn, _STATUS_TABLE)
        row = store.get(args.cycle, args.request)
        if row is None:
            print(f"ไม่พบ {args.cycle}/{args.request}", file=sys.stderr)
            return 1
        cv = int(row["card_version"])
        print(f"target: {args.cycle}/{args.request} status={row['status']} cv={cv}")
        if plan:
            ok = row["status"] == "PENDING"
            print(f"[DRY-RUN] {'จะ bump เป็น cv=' + str(cv + 1) + ' แล้วส่งการ์ดใบใหม่ถึง owner + admin' if ok else 'จะถูกปฏิเสธ: การ์ดไม่ได้ PENDING (ใช้ resubmit_card.py กับ REJECTED/EXPIRED)'}"
                  " — ไม่ได้เขียน DB และไม่ได้ส่งการ์ด")
            return 0 if ok else 2

        # 1) bump แบบ atomic — ได้เฉพาะถ้ายัง PENDING + version ตรง
        res = store.bump_for_manual_resend(
            cycle_id=args.cycle, request_id=args.request, card_version=cv)
        if not res["ok"]:
            print(f"ปฏิเสธ manual resend: {res['reason']} "
                  f"(status={res.get('current_status')} cv={res.get('current_card_version')})",
                  file=sys.stderr)
            return 2
        next_cv = int(res["next_card_version"])
        print(f"bumped -> cv={next_cv} (เตรียมส่งการ์ดใบใหม่)")
    finally:
        conn.close()

    # 2) ส่งการ์ดใบใหม่ (event_id ใหม่, card_version = next_cv) ผ่าน path ปกติ
    sent = send_card(
        source_key=row["source_key"], routing_value=row["routing_value"],
        cycle_id=args.cycle, request_id=args.request,
        record_count=int(row.get("record_count") or 0),
        expiry_hours=args.expiry_hours, dry_run=dry,
        card_version=next_cv,
        # bump เพิ่งตั้งแถวเป็น PENDING next_cv; เขียนทับเฉพาะถ้ายังอยู่สถานะนั้น
        # (ถ้ามีคนกดแทรกระหว่าง bump กับ send จะได้ RaceLostError ไม่ทับผลการกด)
        expected_card_version=next_cv, expected_status="PENDING",
    )
    print(f"SENT v{sent.get('card_version')} -> {sent.get('recipient_upn')} "
          f"(http {sent.get('http_status')})")
    print(f"event_id ใหม่ = {sent.get('event_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
