"""Delete the test data of one source so a cycle can be run again from scratch.

Removes, for the given source only: cards (approval_status), callback log, send snapshots
(header + rows), final-table rows, load status. scan_load_log is kept as history.
Monthly snapshot tables are dropped only when named with --drop-table.

  py scripts/_reset_source_test_data.py NON_SAP_UPPC --system NON_SAP --drop-table NON_SAP_202612 [--yes]
"""
import argparse
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from _db import connect
import wide_layout as wl

ap = argparse.ArgumentParser()
ap.add_argument("source_key")
ap.add_argument("--system", required=True, choices=["SAP", "NON_SAP"])
ap.add_argument("--drop-table", action="append", default=[])
ap.add_argument("--yes", action="store_true")
a = ap.parse_args()
for t in a.drop_table:
    if not re.fullmatch(r"(NON_SAP|SAP)_\d{6}", t):
        raise SystemExit(f"refusing to drop {t!r}: not a monthly snapshot name")

snap, tgt = wl.snapshot_table(a.system), wl.target_table(a.system)
conn = connect(); conn.autocommit = False; cur = conn.cursor()
s = a.source_key
steps = [
    ("approval_log", "DELETE FROM approval.approval_log WHERE request_id LIKE ? ", (s + ":%",)),
    ("approval_status", "DELETE FROM approval.approval_status WHERE source_key = ?", (s,)),
    ("snapshot rows", f"DELETE FROM {snap} WHERE snapshot_header_id IN "
                      "(SELECT snapshot_header_id FROM approval.approval_snapshot_header WHERE source_key = ?)", (s,)),
    ("snapshot headers", "DELETE FROM approval.approval_snapshot_header WHERE source_key = ?", (s,)),
    ("final table rows", f"DELETE FROM {tgt} WHERE source_key = ?", (s,)),
    ("source_load_status", "DELETE FROM ops.source_load_status WHERE source_key = ?", (s,)),
]
for name, sql, p in steps:
    if a.yes:
        cur.execute(sql, *p); print(f"{name}: deleted {cur.rowcount}")
    else:
        count_sql = re.sub(r"^DELETE FROM", "SELECT COUNT(*) FROM", sql)
        cur.execute(count_sql, *p); print(f"{name}: would delete {cur.fetchone()[0]}")
for t in a.drop_table:
    cur.execute("SELECT COUNT(*) FROM sys.tables WHERE name = ? AND schema_id = SCHEMA_ID('dbo')", t)
    exists = cur.fetchone()[0]
    if a.yes and exists:
        cur.execute(f"DROP TABLE dbo.[{t}]"); print(f"dropped dbo.{t}")
    else:
        print(f"{'would drop' if exists else 'absent'}: dbo.{t}")
if a.yes:
    conn.commit(); print("committed")
else:
    conn.rollback(); print("dry run only (add --yes)")
