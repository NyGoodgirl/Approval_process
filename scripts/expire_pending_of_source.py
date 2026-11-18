"""Mark the PENDING cards of ONE source as EXPIRED, without resending anything.

For retiring a source: its rules are inactive, so the daily expire_and_resend job could not resend
its overdue cards anyway and would log an error for each. This does the same state change the job
does first (PENDING -> EXPIRED, atomic: only if the card is still PENDING at that card_version) and
stops there. It never sends a card and never touches APPROVED / REJECTED cards.

  py scripts/expire_pending_of_source.py --source-key HR_POSITION --dry-run
  py scripts/expire_pending_of_source.py --source-key HR_POSITION
"""
import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--source-key", required=True, help="only cards of this source are touched")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()

conn = connect()
try:
    store = ApprovalStatusStore(conn, "approval.approval_status")
    pending = store.list_pending(source_key=a.source_key)
    print(f"PENDING cards of {a.source_key}: {len(pending)}")
    moved = 0
    for r in pending:
        label = f"{r['cycle_id']}/{r['request_id']} v{r['card_version']} (expires {r['expires_at']})"
        if a.dry_run:
            print(f"  would expire: {label}")
            continue
        ok = store.mark_expired(cycle_id=r["cycle_id"], request_id=r["request_id"],
                                card_version=int(r["card_version"]))
        print(f"  {'EXPIRED' if ok else 'skipped (status changed meanwhile)'}: {label}")
        moved += 1 if ok else 0
    left = len(store.list_pending(source_key=a.source_key))
    print(f"{'[DRY-RUN] ' if a.dry_run else ''}expired {moved}; PENDING left for this source: {left}")
finally:
    conn.close()
