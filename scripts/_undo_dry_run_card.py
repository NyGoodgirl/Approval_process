"""Remove the PENDING row + snapshot that a `send_card --no-send` (formerly --dry-run) left for one (source, company, cycle).

Only touches a card that was never sent (notified row exists but no approval_log event and status PENDING).
  py scripts/_undo_dry_run_card.py SAP_0740 0740 2026-12 [--yes]
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect

source, company, cycle = sys.argv[1:4]
yes = "--yes" in sys.argv
conn = connect(); conn.autocommit = False; cur = conn.cursor()
cur.execute("SELECT status, card_version FROM approval.approval_status WHERE cycle_id=? AND request_id=?",
            cycle, f"{source}:{company}")
st = cur.fetchall()
cur.execute("SELECT snapshot_header_id, card_version, row_count FROM approval.approval_snapshot_header "
            "WHERE cycle_id=? AND source_key=? AND company_code=?", cycle, source, company)
hdr = cur.fetchall()
print("status rows:", [tuple(r) for r in st]); print("snapshot headers:", [tuple(r) for r in hdr])
if [r[0] for r in st] != ["PENDING"]:
    raise SystemExit("refusing: not exactly one PENDING row")
if not yes:
    raise SystemExit("dry run only; add --yes")
for h in hdr:
    for t in ("approval_snapshot_sap", "approval_snapshot_non_sap"):
        cur.execute(f"DELETE FROM approval.{t} WHERE snapshot_header_id=?", h[0])
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE snapshot_header_id=?", h[0])
cur.execute("DELETE FROM approval.approval_status WHERE cycle_id=? AND request_id=? AND status='PENDING'",
            cycle, f"{source}:{company}")
conn.commit(); print("removed")
