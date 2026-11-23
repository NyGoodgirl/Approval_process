"""Read-only: do the HR_POSITION rules in the database still hold approver/admin of the list rows?

Run before deleting the HR_POSITION rows from the SharePoint list, so the DB is the record of who
those approvers were. Prints counts only, no emails.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

c = connect()
cur = c.cursor()
cur.execute("SELECT COUNT(*), SUM(CASE WHEN approver_upn IS NOT NULL AND approver_upn <> '' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN admin_upn IS NOT NULL AND admin_upn <> '' THEN 1 ELSE 0 END), "
            "SUM(CAST(active AS INT)) FROM approval.routing_rule WHERE source_key = 'HR_POSITION'")
n, owners, admins, active = cur.fetchone()
print(f"HR_POSITION rules in the DB: {n} (with owner: {owners}, with admin: {admins}, active: {active})")
cur.execute("SELECT COUNT(*) FROM approval.routing_rule_history WHERE source_key = 'HR_POSITION'")
print("history rows:", cur.fetchone()[0])
c.close()
