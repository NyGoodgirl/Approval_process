"""Switch a source in approval.source_registry on or off (the active column).

Nothing is deleted. A source that is off is not read, not sent and not scanned; its rules, cards,
snapshots and target rows stay as they are. Switching OFF is refused while any routing rule of the
source is still active, so a source cannot be shut under a company that is still sending cards.

  py scripts/set_source_active.py --source-key HR_POSITION --off --dry-run
  py scripts/set_source_active.py --source-key HR_POSITION --off
  py scripts/set_source_active.py --source-key HR_POSITION --on
"""
import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--source-key", required=True)
g = ap.add_mutually_exclusive_group(required=True)
g.add_argument("--on", action="store_true")
g.add_argument("--off", action="store_true")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
want = 1 if a.on else 0

conn = connect()
try:
    cur = conn.cursor()
    cur.execute("SELECT source_system, [layout], active FROM approval.source_registry WHERE source_key = ?",
                a.source_key)
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f"{a.source_key} is not in source_registry")
    system, layout, now = row[0], row[1], int(bool(row[2]))
    cur.execute("SELECT COUNT(*), SUM(CAST(active AS INT)) FROM approval.routing_rule WHERE source_key = ?",
                a.source_key)
    rules, active_rules = cur.fetchone()
    print(f"{a.source_key}: {system} / {layout} / active={now}; rules: {rules} (active: {active_rules or 0})")
    if now == want:
        print("already in that state, nothing to do")
        raise SystemExit(0)
    if want == 0 and (active_rules or 0) > 0:
        raise SystemExit(f"STOP: {active_rules} rule(s) of {a.source_key} are still active; "
                         "set them to Active = No in the SharePoint list and sync first")
    if a.dry_run:
        print(f"[DRY-RUN] would set active = {want}")
        raise SystemExit(0)
    cur.execute("UPDATE approval.source_registry SET active = ?, "
                "updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE source_key = ?", want, a.source_key)
    conn.commit()
    print(f"active = {want}")
finally:
    conn.close()
