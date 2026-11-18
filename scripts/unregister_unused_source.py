"""Remove a source_registry row that nothing uses yet (undo of a registration).

Refuses when anything refers to the source: routing rules, cards, snapshots, target rows, load status
or merge log. It is for a source that was registered but never used; a source with history is
switched off with active = 0 instead.

  py scripts/unregister_unused_source.py --source-key SAP_0750 --dry-run
  py scripts/unregister_unused_source.py --source-key SAP_0750
"""
import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--source-key", required=True)
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()

CHECKS = [
    ("routing_rule", "SELECT COUNT(*) FROM approval.routing_rule WHERE source_key = ?"),
    ("approval_status", "SELECT COUNT(*) FROM approval.approval_status WHERE source_key = ?"),
    ("approval_snapshot_header", "SELECT COUNT(*) FROM approval.approval_snapshot_header WHERE source_key = ?"),
    ("dbo.non_sap_target", "SELECT COUNT(*) FROM dbo.non_sap_target WHERE source_key = ?"),
    ("dbo.sap_target", "SELECT COUNT(*) FROM dbo.sap_target WHERE source_key = ?"),
    ("ops.source_load_status", "SELECT COUNT(*) FROM ops.source_load_status WHERE source_key = ?"),
    ("scan_load_log", "SELECT COUNT(*) FROM approval.scan_load_log WHERE source_key = ?"),
]
conn = connect()
try:
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM approval.source_registry WHERE source_key = ?", a.source_key)
    if cur.fetchone()[0] != 1:
        raise SystemExit(f"{a.source_key} is not in source_registry")
    used = {}
    for label, sql in CHECKS:
        cur.execute(sql, a.source_key)
        n = cur.fetchone()[0]
        if n:
            used[label] = n
    if used:
        raise SystemExit(f"STOP: {a.source_key} is in use: {used}")
    print(f"{a.source_key}: nothing refers to it")
    if a.dry_run:
        print("[DRY-RUN] nothing deleted")
    else:
        cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", a.source_key)
        conn.commit()
        print("registry row deleted")
finally:
    conn.close()
