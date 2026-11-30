"""Daily job: expire cards past their deadline and resend a fresh one.

Walk every PENDING card. If it's overdue, atomically move it to EXPIRED, then
resend through send_card with card_version bumped by one. Going through send_card
keeps resend on the exact same path as the first send.

mark_expired only succeeds if the card is still PENDING with the matching
card_version, so a card someone just approved or rejected won't get resent.

Cycle cut-off: a card belongs to a monthly cycle (YYYY-MM) and must be decided
within that month, because the monthly scan on the 1st loads APPROVED cards into
the target. Once we reach the 1st of the month *after* the card's cycle, a card
still PENDING has missed its window, so we move it to EXPIRED and stop resending
it (no point emailing about a cycle that already loaded). Such a card stays
EXPIRED for good -- that lingering EXPIRED is the signal that a source was never
actioned for its whole cycle. Still manually resubmittable like any EXPIRED.

Grace: a card counts as overdue when expires_at <= now + 60 minutes (--grace-minutes). Cards
resent by this job get expires_at a little after the job's own start time, and the first card
(sent 06:30) expires after the 06:00 run; without grace both would be skipped for another day.
send_card clamps expires_at to the cycle cut-off (00:00 on the 1st), so a card can never be
approved after the monthly scan window.

Run: py src/expire_and_resend.py [--dry-run | --no-send] [--now 2026-11-02T00:05:00Z]
  --dry-run  show the plan only; nothing is written or sent
  --no-send  do everything except the Power Automate call (testing only)
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List, Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore, RaceLostError  # noqa: E402
from approval_store import cycle_cutoff as _cycle_cutoff  # noqa: E402,F401  (shared; tests import it from here)
from send_card import send_card  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"

# เผื่อเวลาตอนตัดสินว่าการ์ดหมดอายุ: ใบที่ส่งตอนงานรันก่อนหน้า/ใบแรก 06:30 จะได้ expires_at
# เลย 06:00 ของวันถัดไปเล็กน้อย ถ้าเทียบตรงๆ จะถูกข้ามไปอีกวัน
EXPIRY_GRACE_MINUTES = 60

_ICT = timezone(timedelta(hours=7))


def _parse_dt(value: Any) -> datetime:
    """Turn a datetime or ISO string into an aware Thai-time (ICT) datetime.

    Values stored in the DB are naive Thai time, so anything without a tzinfo is
    treated as ICT. Values with a tzinfo are converted to ICT before comparing.
    """
    if isinstance(value, datetime):
        return value.astimezone(_ICT) if value.tzinfo is not None else value.replace(tzinfo=_ICT)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.astimezone(_ICT) if parsed.tzinfo is not None else parsed.replace(tzinfo=_ICT)


def expire_and_resend(
    *, now_utc: Optional[Any] = None, dry_run: bool = False,
    expiry_hours: int = 24, source_key: Optional[str] = None, plan_only: bool = False,
    grace_minutes: int = EXPIRY_GRACE_MINUTES,
) -> dict:
    """Expire overdue PENDING cards and resend each with card_version bumped.

    now_utc defaults to the current time; pass it to test against a fixed clock.
    source_key limits the run to one source; None covers every source. Returns a
    summary with counts for checked, expired, resent, skipped, and errors.

    dry_run skips only the Power Automate call: cards are still moved to EXPIRED and the
    new version is written to the DB (tests rely on this). plan_only changes nothing at
    all and just reports which cards would be expired, resent, or lapsed.
    """
    now = _parse_dt(now_utc) if now_utc is not None else datetime.now(timezone(timedelta(hours=7)))
    conn = connect()
    expired: List[dict] = []
    resent: List[dict] = []
    lapsed: List[dict] = []  # ข้ามเดือนแล้ว: mark EXPIRED ค้างไว้ ไม่ resend
    skipped_not_due: List[dict] = []
    skipped_race: List[dict] = []
    errors: List[dict] = []
    planned: List[dict] = []  # plan_only: ใบที่จะถูกจัดการ (ไม่ได้ทำจริง)
    try:
        store = ApprovalStatusStore(conn, _STATUS_TABLE)
        pending = store.list_pending(source_key=source_key)
        scope = f" source_key={source_key}" if source_key else ""
        print(f"พบ PENDING {len(pending)} ใบ (เวลาอ้างอิง {now.isoformat()}){scope}")

        for row in pending:
            cycle_id = row["cycle_id"]
            request_id = row["request_id"]
            card_version = int(row["card_version"])
            exp_raw = row.get("expires_at")
            key = {"cycle_id": cycle_id, "request_id": request_id,
                   "card_version": card_version}

            # ไม่มีกำหนดหมดอายุ ข้ามไป
            if exp_raw is None:
                skipped_not_due.append({**key, "reason": "no_expiry"})
                continue

            expires_at = _parse_dt(exp_raw)
            # ถือว่าหมดอายุเมื่อ expires_at ไม่เกิน now + grace (ดู EXPIRY_GRACE_MINUTES)
            if now + timedelta(minutes=grace_minutes) < expires_at:
                skipped_not_due.append({**key, "expires_at": expires_at.isoformat()})
                continue

            if plan_only:
                # แค่รายงาน ไม่แตะ DB และไม่ส่งอะไรเลย
                cutoff = _cycle_cutoff(cycle_id)
                will_lapse = cutoff is not None and now >= cutoff
                planned.append({**key, "action": "EXPIRE" if will_lapse else "EXPIRE_AND_RESEND"})
                print(f"[PLAN] {cycle_id}/{request_id} v{card_version}: "
                      f"{'EXPIRE (ข้ามเดือน ไม่ resend)' if will_lapse else f'EXPIRE แล้ว resend เป็น v{card_version + 1}'}")
                continue

            # หมดอายุแล้ว มาร์คเป็น EXPIRED แบบ atomic
            moved = store.mark_expired(
                cycle_id=cycle_id, request_id=request_id, card_version=card_version,
            )
            if not moved:
                # มีคนตอบหรือ expire ไปก่อนแล้ว ไม่ต้อง resend
                skipped_race.append({**key, "reason": "status_changed_before_expire"})
                continue
            expired.append(key)
            print(f"EXPIRED: {cycle_id}/{request_id} v{card_version}")

            # เส้นตัดรายเดือน: พอถึงวันที่ 1 ของเดือนถัดจาก cycle การ์ดนี้ตกรอบโหลดแล้ว
            # -> คงสถานะ EXPIRED ค้างไว้ ไม่ resend (EXPIRED ค้าง = source ไม่ถูก action ทั้งรอบ)
            cutoff = _cycle_cutoff(cycle_id)
            if cutoff is not None and now >= cutoff:
                lapsed.append({**key, "cycle_cutoff": cutoff.isoformat()})
                print(f"LAPSED : {cycle_id}/{request_id} v{card_version} "
                      f"(ข้ามเดือน cutoff {cutoff.isoformat()}) — ไม่ resend")
                continue

            # resend การ์ดใบใหม่ (card_version+1) ผ่าน path เดียวกับส่งครั้งแรก
            try:
                res = send_card(
                    source_key=row["source_key"],
                    routing_value=row["routing_value"],
                    cycle_id=cycle_id,
                    request_id=request_id,
                    record_count=int(row.get("record_count") or 0),
                    expiry_hours=expiry_hours,
                    dry_run=dry_run,
                    card_version=card_version + 1,
                    # row เพิ่งถูก mark_expired -> EXPIRED ที่ version เดิม. เขียนทับเฉพาะถ้า
                    # ยังอยู่ EXPIRED+version นั้น (กัน decision/resend อื่นแทรกถูกลบเงียบ)
                    expected_card_version=card_version,
                    expected_status="EXPIRED",
                )
                resent.append({
                    "cycle_id": cycle_id, "request_id": request_id,
                    "card_version": res.get("card_version"),
                    "event_id": res.get("event_id"),
                    "http_status": res.get("http_status"),
                })
                print(f"RESENT : {cycle_id}/{request_id} v{card_version + 1} "
                      f"(http {res.get('http_status')})")
            # ดัก SystemExit ด้วย เพราะ send_card ใช้ raise SystemExit ตอน config/cycle ผิด
            # มี process อื่น resend ใบนี้แทรกก่อนในจังหวะ mark_expired -> send_card
            # row ไม่ได้อยู่ version เดิมแล้ว ไม่เขียนทับ — race ปกติ ไม่ใช่ error
            except RaceLostError:
                skipped_race.append({**key, "reason": "card_resent_by_other_before_resend"})
                print(f"SKIP (raced): {cycle_id}/{request_id} v{card_version}")
            # ใบเดียวพังต้องไม่ทำให้ทั้ง batch ตาย — บันทึก error แล้วไปใบถัดไป
            except (Exception, SystemExit) as exc:
                # resend ล้มหลัง mark_expired: การ์ดค้าง EXPIRED และวันถัดไปงานนี้จะไม่หยิบอีก (หยิบเฉพาะ PENDING)
                # จึงต้องให้คนแก้: บอกคำสั่งส่งใหม่ที่พร้อมรัน และ main() คืน exit 1 ให้ scheduler เห็น
                fix = (f"py src/resubmit_card.py --source-key {row['source_key']} "
                       f"--routing-value {row['routing_value']} --cycle {cycle_id}")
                errors.append({**key, "error": str(exc), "card_left": "EXPIRED", "fix": fix})
                print(f"ERROR resend {cycle_id}/{request_id}: {exc}", file=sys.stderr)
                print(f"      การ์ดค้าง EXPIRED (จะไม่ถูกส่งใหม่อัตโนมัติ) แก้สาเหตุแล้วรัน: {fix}", file=sys.stderr)

        return {
            "checked": len(pending),
            "expired": len(expired),
            "resent": len(resent),
            "lapsed": len(lapsed),
            "skipped_not_due": len(skipped_not_due),
            "skipped_race": len(skipped_race),
            "errors": len(errors),
            "dry_run": dry_run,
            "plan_only": plan_only,
            "planned": len(planned),
            "planned_detail": planned,
            "now_utc": now.isoformat(),
            "resent_detail": resent,
            "lapsed_detail": lapsed,
            "error_detail": errors,
        }
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="งานรายวัน expire + resend (Flow 4)")
    ap.add_argument("--dry-run", action="store_true",
                    help="ดูแผนเฉยๆ: บอกว่าใบไหนจะหมดอายุ/ส่งใหม่ โดยไม่แก้ DB และไม่ส่งอะไร")
    ap.add_argument("--no-send", action="store_true",
                    help="ทำงานจริงกับ DB (mark EXPIRED + บันทึกการ์ดใบใหม่) แต่ไม่ยิง Power Automate — "
                         "ใช้ทดสอบเท่านั้น การ์ดใบเก่าจะใช้ไม่ได้และใบใหม่ไม่ถึงผู้อนุมัติ")
    ap.add_argument("--now", default=None,
                    help="เวลาอ้างอิง ISO (เช่น 2026-11-02T00:05:00Z) — เริ่มต้น=ตอนนี้ UTC")
    ap.add_argument("--expiry-hours", type=int, default=24,
                    help="อายุการ์ดใบใหม่ที่ resend (ชม.)")
    ap.add_argument("--grace-minutes", type=int, default=EXPIRY_GRACE_MINUTES,
                    help="เผื่อเวลา: การ์ดที่ expires_at ไม่เกิน now+N นาทีถือว่าหมดอายุ (default 60)")
    ap.add_argument("--source-key", default=None,
                    help="ประมวลผลเฉพาะ source_key นี้ (เริ่มต้น=ทุก source)")
    args = ap.parse_args()

    plan = args.dry_run or os.environ.get("DRY_RUN", "").strip() == "1"
    # อ่านผลที่ผู้อนุมัติกดไว้ใน SharePoint list ก่อนทุกครั้ง ไม่งั้นคำตอบที่กดก่อนหมดอายุ
    # แต่ Python ยังไม่ได้อ่าน (รอบ 30 นาที) จะโดน mark EXPIRED แล้วหายไป
    if not plan and not args.no_send and args.now is None:
        try:
            from callback_app import run_pass
            run_pass(lock_wait_seconds=120)
        except Exception as exc:  # noqa: BLE001 — อ่านผลล้มต้องไม่บล็อกงานหมดอายุ
            print(f"[WARN] อ่านผลจาก SharePoint ก่อน expire ไม่สำเร็จ: {type(exc).__name__}",
                  file=sys.stderr)
    summary = expire_and_resend(now_utc=args.now, dry_run=args.no_send, plan_only=plan,
                                expiry_hours=args.expiry_hours,
                                source_key=args.source_key,
                                grace_minutes=args.grace_minutes)
    import json
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # 1 = มีการ์ดที่ resend ไม่สำเร็จ (ค้าง EXPIRED ต้องให้คนแก้) — scheduler จะเห็นว่าล้ม
    # skipped_race ไม่นับ (มีคนกด/ส่งแทรกก่อน เป็นเรื่องปกติ)
    return 1 if summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
