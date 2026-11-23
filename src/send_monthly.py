"""Monthly job: send the first approval card of the cycle on the 25th.

On the 25th, every active company in routing_rule gets one card for the current
month's cycle (run on 2026-11-25 -> cycle 2026-11). That card then follows the
existing daily job, expire/resend (06:00), until the merge on the 1st of next month.
(Every card already goes to the owner and the admin together; escalate_to_admin is retired.)

A company is skipped when:
  - its routing_rule or source_registry row is inactive
  - it is closed (closed_from_cycle <= cycle)
  - it already has a card in approval_status for this cycle (so a re-run is safe;
    later versions are handled by expire/resend, not here)

Each company is sent on its own; one failure is logged and the job moves on.
Exit code: 0 all sent/skipped, 1 at least one company failed, 2 fatal error.

Run:
  py src/send_monthly.py --dry-run                 # plan only, no card is sent
  py src/send_monthly.py                           # cycle = current month (Thai time)
  py src/send_monthly.py --cycle 2026-11 --source-key SAP_0740
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_RULE = f"[{_SCHEMA}].[routing_rule]"
_REG = f"[{_SCHEMA}].[source_registry]"
_STATUS = f"[{_SCHEMA}].[approval_status]"

_ICT = timezone(timedelta(hours=7))
_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def current_cycle(now: Optional[datetime] = None) -> str:
    """Cycle of the month we are in, in Thai time (2026-11-25 -> 2026-11)."""
    return (now or datetime.now(_ICT)).astimezone(_ICT).strftime("%Y-%m")


def plan_sends(
    rules: Iterable[Dict[str, Any]], already_sent: Set[Tuple[str, str]], cycle: str,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str, str]]]:
    """Split active rules into (to_send, skipped-with-reason). Pure, no I/O."""
    to_send: List[Tuple[str, str]] = []
    skipped: List[Tuple[str, str, str]] = []
    for r in rules:
        key = (r["source_key"], r["routing_value"])
        closed = (r.get("closed_from_cycle") or "").strip()
        if closed and closed <= cycle:
            skipped.append((*key, f"ปิดบริษัทแล้วตั้งแต่ {closed}"))
        elif key in already_sent:
            skipped.append((*key, "ส่งการ์ดรอบนี้ไปแล้ว"))
        else:
            to_send.append(key)
    return to_send, skipped


def load_rules(conn, source_key: Optional[str]) -> List[Dict[str, Any]]:
    sql = (f"SELECT r.source_key, r.routing_value, r.closed_from_cycle FROM {_RULE} r "
           f"JOIN {_REG} reg ON reg.source_key = r.source_key "
           "WHERE r.active = 1 AND reg.active = 1")
    params: tuple = ()
    if source_key:
        sql += " AND r.source_key = ?"
        params = (source_key,)
    sql += " ORDER BY r.source_key, r.routing_value"
    cur = conn.cursor()
    cur.execute(sql, *params)
    return [{"source_key": a, "routing_value": b, "closed_from_cycle": c}
            for a, b, c in cur.fetchall()]


def load_already_sent(conn, cycle: str) -> Set[Tuple[str, str]]:
    cur = conn.cursor()
    cur.execute(f"SELECT source_key, routing_value FROM {_STATUS} WHERE cycle_id = ?", cycle)
    return {(a, b) for a, b in cur.fetchall()}


def run(*, cycle: str, source_key: Optional[str], dry_run: bool, expiry_hours: int) -> int:
    from _db import connect
    from send_card import send_card

    conn = connect()
    try:
        rules = load_rules(conn, source_key)
        sent_before = load_already_sent(conn, cycle)
    finally:
        conn.close()

    to_send, skipped = plan_sends(rules, sent_before, cycle)
    print(f"รอบ {cycle}: บริษัท active {len(rules)}, จะส่ง {len(to_send)}, ข้าม {len(skipped)}")
    for sk, co, why in skipped:
        print(f"  [SKIP] {sk}/{co}: {why}")

    failed: List[Tuple[str, str, str]] = []
    for sk, co in to_send:
        if dry_run:
            print(f"  [DRY-RUN] จะส่ง {sk}/{co}")
            continue
        try:
            res = send_card(source_key=sk, routing_value=co, cycle_id=cycle,
                            expiry_hours=expiry_hours)
            print(f"  [SENT] {sk}/{co} -> {', '.join(res.get('sent_to') or [])} "
                  f"({res.get('record_count')} แถว)")
        # send_card raises SystemExit on bad config; keep going with the next company
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            failed.append((sk, co, f"{type(exc).__name__}: {exc}"))
            print(f"  [FAIL] {sk}/{co}: {type(exc).__name__}: {exc}", file=sys.stderr)

    if not dry_run:
        print(f"สรุป: ส่ง {len(to_send) - len(failed)}, ล้มเหลว {len(failed)}, ข้าม {len(skipped)}")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="ส่งการ์ดใบแรกของรอบ (วันที่ 25) ให้ทุกบริษัทที่ active")
    ap.add_argument("--cycle", help="YYYY-MM (ว่าง = เดือนปัจจุบันตามเวลาไทย)")
    ap.add_argument("--source-key", help="จำกัดเฉพาะ source นี้")
    ap.add_argument("--expiry-hours", type=int, default=24)
    ap.add_argument("--dry-run", action="store_true", help="แสดงแผน ไม่ส่งการ์ด")
    args = ap.parse_args()
    cycle = args.cycle or current_cycle()
    if not _CYCLE_RE.fullmatch(cycle):
        print(f"[FATAL] cycle ต้องเป็น YYYY-MM: {cycle!r}", file=sys.stderr)
        return 2
    try:
        return run(cycle=cycle, source_key=args.source_key, dry_run=args.dry_run,
                   expiry_hours=args.expiry_hours)
    except Exception as exc:  # noqa: BLE001
        print(f"[FATAL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
