"""[LEGACY — not scheduled] Escalation: send an admin-only card near the deadline.

Retired: every card (first send and every daily resend) already goes to the owner
AND the admin at the same time, so there is nothing left to escalate. Worse, this
job sends a new card_version to the admin only, which turns the owner's card into
STALE_CARD without giving the owner a new one. scheduler/register_tasks.ps1 removes
the ApprovalEscalateAdminDaily task; the code is kept for manual use only.

Each PENDING card that hasn't been escalated gets marked atomically, then
resent to the admin through send_card with card_version bumped.

Run: py src/escalate_to_admin.py --dry-run [--now 2026-11-30T12:00:00+07:00] [--lead-days 1]
     py src/escalate_to_admin.py --i-know-this-is-legacy [--force]   # refuses without the flag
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
from config_store import ConfigStore  # noqa: E402
from send_card import send_card  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"
_DEFAULT_LEAD_DAYS = int(os.environ.get("ESCALATE_LEAD_DAYS", "1"))


_ICT = timezone(timedelta(hours=7))


def _parse_dt(value: Any) -> datetime:
    """Turn a datetime or ISO string into an aware Thai-time (ICT) datetime.

    DB values are naive Thai time -> treat tz-naive as ICT; convert tz-aware to ICT.
    """
    if isinstance(value, datetime):
        return value.astimezone(_ICT) if value.tzinfo is not None else value.replace(tzinfo=_ICT)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.astimezone(_ICT) if parsed.tzinfo is not None else parsed.replace(tzinfo=_ICT)


def _first_of_next_month(now: datetime) -> datetime:
    """Midnight Thai time on the 1st of next month, when the monthly scan runs."""
    year, month = now.year, now.month
    if month == 12:
        year, month = year + 1, 1
    else:
        month += 1
    return datetime(year, month, 1, 0, 0, 0, tzinfo=_ICT)


def escalate_to_admin(
    *, now_utc: Optional[Any] = None, lead_days: int = _DEFAULT_LEAD_DAYS,
    dry_run: bool = False, expiry_hours: int = 24,
    source_key: Optional[str] = None, force: bool = False, plan_only: bool = False,
) -> dict:
    """Escalate not-yet-escalated PENDING cards once within lead_days of the deadline.

    force=True skips the deadline check and escalates every eligible card now.
    Returns a summary with the deadline, window flag, and counts.

    dry_run skips only the Power Automate call (the DB is still updated; tests rely on it).
    plan_only changes nothing and just reports which cards would be escalated.
    """
    now = _parse_dt(now_utc) if now_utc is not None else datetime.now(timezone(timedelta(hours=7)))
    deadline = _first_of_next_month(now)
    escalate_from = deadline - timedelta(days=lead_days)
    in_window = force or (now >= escalate_from)

    escalated: List[dict] = []
    skipped_no_admin: List[dict] = []
    skipped_race: List[dict] = []
    errors: List[dict] = []
    planned: List[dict] = []  # plan_only: ใบที่จะถูก escalate (ยังไม่ได้ทำจริง)

    conn = connect()
    try:
        store = ApprovalStatusStore(conn, _STATUS_TABLE)
        cfg = ConfigStore(conn, _SCHEMA)

        if not in_window:
            print(f"ยังไม่ถึงหน้าต่าง escalate: now={now.isoformat()} "
                  f"escalate_from={escalate_from.isoformat()} (deadline {deadline.isoformat()})")
            return {
                "deadline_utc": deadline.isoformat(),
                "escalate_from_utc": escalate_from.isoformat(),
                "in_window": False, "now_utc": now.isoformat(),
                "escalated": 0, "skipped_no_admin": 0, "skipped_race": 0, "errors": 0,
            }

        pending = store.list_pending_unescalated(source_key=source_key)
        scope = f" source_key={source_key}" if source_key else ""
        print(f"พบ PENDING ที่ยังไม่ escalate {len(pending)} ใบ "
              f"(deadline {deadline.isoformat()}, lead {lead_days}d){scope}")

        for row in pending:
            cycle_id = row["cycle_id"]
            request_id = row["request_id"]
            card_version = int(row["card_version"])
            key = {"cycle_id": cycle_id, "request_id": request_id, "card_version": card_version}

            # ต้องมี admin ใน config ไม่งั้น escalate ไม่ได้
            rule = cfg.resolve_routing(row["source_key"], row["routing_value"]) or {}
            if not (rule.get("admin_upn") or "").strip():
                skipped_no_admin.append({**key, "reason": "no_admin_in_routing_rule"})
                print(f"SKIP (no admin): {cycle_id}/{request_id} "
                      f"[{row['source_key']}/{row['routing_value']}]")
                continue

            if plan_only:
                planned.append({**key, "admin_upn": rule["admin_upn"]})
                print(f"[PLAN] {cycle_id}/{request_id} v{card_version}: จะส่งต่อให้ admin {rule['admin_upn']}")
                continue

            # มาร์ค escalated แบบ atomic กัน escalate ซ้ำและกันชนกับ callback
            if not store.mark_escalated(cycle_id=cycle_id, request_id=request_id,
                                        card_version=card_version):
                skipped_race.append({**key, "reason": "status_changed_or_already_escalated"})
                continue
            print(f"ESCALATED: {cycle_id}/{request_id} v{card_version} -> admin {rule['admin_upn']}")

            # ส่งการ์ดให้ admin (card_version+1, ป้าย escalated)
            try:
                res = send_card(
                    source_key=row["source_key"], routing_value=row["routing_value"],
                    cycle_id=cycle_id, request_id=request_id,
                    record_count=int(row.get("record_count") or 0),
                    expiry_hours=expiry_hours, dry_run=dry_run,
                    card_version=card_version + 1, escalate_to_admin=True,
                    # row ยัง PENDING cv เดิม (owner ยังกดได้) — เขียนทับเฉพาะถ้ายังอยู่
                    # PENDING+version นั้น. ถ้า owner approve แทรกก่อน (status กลายเป็น
                    # APPROVED แม้ version เดิม) -> guard ไม่ match -> RaceLostError ไม่ลบทิ้ง
                    expected_card_version=card_version,
                    expected_status="PENDING",
                )
                escalated.append({
                    "cycle_id": cycle_id, "request_id": request_id,
                    "card_version": res.get("card_version"),
                    "recipient_upn": res.get("recipient_upn"),
                    "event_id": res.get("event_id"), "http_status": res.get("http_status"),
                })
                print(f"SENT   : {cycle_id}/{request_id} v{card_version + 1} "
                      f"-> {res.get('recipient_upn')} (http {res.get('http_status')})")
            except RaceLostError:
                # owner กด approve/reject ใบเดิมในจังหวะระหว่าง mark_escalated -> send_card
                # การ์ดจบแล้ว ไม่ต้องส่งให้ admin — ถือเป็น race ปกติ ไม่ใช่ error
                skipped_race.append({**key, "reason": "owner_decided_before_escalate_send"})
                print(f"SKIP (owner decided): {cycle_id}/{request_id} v{card_version}")
            except Exception as exc:  # noqa: BLE001
                errors.append({**key, "error": str(exc)})
                print(f"ERROR send {cycle_id}/{request_id}: {exc}", file=sys.stderr)

        return {
            "deadline_utc": deadline.isoformat(),
            "escalate_from_utc": escalate_from.isoformat(),
            "in_window": True, "now_utc": now.isoformat(),
            "checked": len(pending),
            "escalated": len(escalated),
            "skipped_no_admin": len(skipped_no_admin),
            "skipped_race": len(skipped_race),
            "errors": len(errors),
            "dry_run": dry_run,
            "plan_only": plan_only,
            "planned": len(planned),
            "planned_detail": planned,
            "escalated_detail": escalated,
            "skipped_no_admin_detail": skipped_no_admin,
            "error_detail": errors,
        }
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Escalate PENDING ให้ admin ก่อนวันที่ 1")
    ap.add_argument("--dry-run", action="store_true",
                    help="ดูแผนเฉยๆ: บอกว่าใบไหนจะส่งต่อให้ admin โดยไม่แก้ DB และไม่ส่งอะไร")
    ap.add_argument("--no-send", action="store_true",
                    help="ทำงานจริงกับ DB (mark escalated + บันทึกการ์ดใหม่) แต่ไม่ยิง Power Automate — ใช้ทดสอบเท่านั้น")
    ap.add_argument("--now", default=None,
                    help="เวลาอ้างอิง ISO (เช่น 2026-11-30T12:00:00Z) — เริ่มต้น=ตอนนี้ UTC")
    ap.add_argument("--lead-days", type=int, default=_DEFAULT_LEAD_DAYS,
                    help=f"escalate กี่วันก่อนวันที่ 1 (default {_DEFAULT_LEAD_DAYS})")
    ap.add_argument("--expiry-hours", type=int, default=24,
                    help="อายุการ์ด escalate (ชม.)")
    ap.add_argument("--source-key", default=None,
                    help="ประมวลผลเฉพาะ source_key นี้ (เริ่มต้น=ทุก source)")
    ap.add_argument("--force", action="store_true",
                    help="ข้ามเช็ค deadline — escalate ทันที (เทสต์/รันมือ)")
    ap.add_argument("--i-know-this-is-legacy", action="store_true",
                    help="ต้องใส่เพื่อให้ทำงานจริง (ยกเว้น --dry-run): escalate เลิกใช้แล้ว")
    args = ap.parse_args()

    if not args.dry_run and not args.i_know_this_is_legacy:
        print("REFUSED: escalation is retired. It sends a new card to the admin only, which turns the "
              "owner's card into STALE_CARD without giving the owner a new one; every card already goes "
              "to the owner and the admin together.\n"
              "Run with --i-know-this-is-legacy only if you really want an admin-only card "
              "(--dry-run shows the plan without it).", file=sys.stderr)
        return 2

    plan = args.dry_run or os.environ.get("DRY_RUN", "").strip() == "1"
    summary = escalate_to_admin(
        now_utc=args.now, lead_days=args.lead_days, dry_run=args.no_send, plan_only=plan,
        expiry_hours=args.expiry_hours, source_key=args.source_key, force=args.force,
    )
    import json
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
