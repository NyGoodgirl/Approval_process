"""Read-only probe: what would the daily jobs do with the PENDING cards of a retired source?

Calls only the lookups the jobs make first. It never marks anything EXPIRED and never sends.
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
from config_store import ConfigStore  # noqa: E402
import send_card as sc  # noqa: E402

conn = connect()
store = ApprovalStatusStore(conn, "approval.approval_status")
cfg = ConfigStore(conn, "approval")
pending = store.list_pending()
print(f"PENDING cards: {len(pending)}")
for r in pending:
    sk, rv = r["source_key"], r["routing_value"]
    ctx = cfg.resolve_card_context(sk, rv)
    rule = cfg.resolve_routing(sk, rv)
    print(f"  {r['cycle_id']}/{r['request_id']} v{r['card_version']} expires={r['expires_at']}")
    print(f"     resolve_card_context -> {'None' if ctx is None else 'found'}; "
          f"resolve_routing -> {'None' if rule is None else 'found'}")
    # the exact first thing expire_and_resend's resend does (dry-run: nothing is sent)
    try:
        sc.send_card(source_key=sk, routing_value=rv, cycle_id=r["cycle_id"],
                     request_id=r["request_id"], dry_run=True,
                     card_version=int(r["card_version"]) + 1,
                     expected_card_version=int(r["card_version"]), expected_status="EXPIRED")
        print("     send_card(dry_run) -> UNEXPECTEDLY SUCCEEDED")
    except SystemExit as e:
        print(f"     send_card(dry_run) -> SystemExit: {str(e)[:110]}")
    except Exception as e:  # noqa: BLE001
        print(f"     send_card(dry_run) -> {type(e).__name__}: {str(e)[:110]}")

# status of the same cards afterwards: must be unchanged
after = store.list_pending()
print(f"PENDING cards after the probe: {len(after)} (unchanged: {len(after) == len(pending)})")
conn.close()
