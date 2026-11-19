"""Read-only: which objects the old tests need, and are they there?"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

c = connect()
cur = c.cursor()
need = ["dbo.hr_position", "dbo.hr_position_target", "dbo.ods_source_b", "dbo.ods_source_c",
        "dbo.ods_hr_position", "dbo.non_sap_target", "dbo.sap_target",
        "approval.approval_snapshot", "approval.approval_snapshot_header", "approval.approval_status",
        "approval.approval_log", "approval.scan_load_log", "ops.source_load_status"]
for t in need:
    cur.execute("SELECT OBJECT_ID(?)", t)
    print(f"{t:<40} {'ok' if cur.fetchone()[0] else 'MISSING'}")
cur.execute("SELECT DATABASEPROPERTYEX(DB_NAME(), 'IsSnapshotIsolationOn')")
print("snapshot isolation allowed:", cur.fetchone()[0])
cur.execute("SELECT COUNT(*) FROM approval.approval_status WHERE status = 'PENDING'")
print("PENDING cards in DB:", cur.fetchone()[0])
c.close()
