"""Read-only: cards by status, and the routing rules of the two test sources."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

c = connect()
cur = c.cursor()
cur.execute("SELECT status, COUNT(*) FROM approval.approval_status GROUP BY status ORDER BY status")
print("cards by status:", [tuple(r) for r in cur.fetchall()])
cur.execute("SELECT source_key, routing_value, status, load_status FROM approval.approval_status "
            "WHERE cycle_id = '2026-11' ORDER BY source_key, routing_value")
print("cycle 2026-11:")
for r in cur.fetchall():
    print("  ", tuple(r))
cur.execute("SELECT source_key, routing_value, source_system, target_table, active, "
            "CASE WHEN admin_upn IS NULL THEN 'no admin' ELSE 'has admin' END "
            "FROM approval.routing_rule WHERE source_key IN ('NON_SAP_UPPC', 'SAP_0740')")
print("rules of the two test sources (source, company, system, target_table, active, admin):")
for r in cur.fetchall():
    print("  ", tuple(r))
c.close()
