"""Read-only check of the wide tables (final names), the old *_old7 tables, and leftovers of the
WIDE verification."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

c = connect()
cur = c.cursor()
for t in ("approval.approval_snapshot_non_sap", "dbo.non_sap_target",
          "approval.approval_snapshot_sap", "dbo.sap_target",
          "dbo.non_sap_target_old7", "dbo.sap_target_old7"):
    cur.execute("SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID(?)", t)
    ncol = cur.fetchone()[0]
    if not ncol:
        print(f"{t:<42} (does not exist)")
        continue
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    print(f"{t:<42} columns={ncol:<4} rows={cur.fetchone()[0]}")

for t in ("dbo.non_sap_target", "dbo.sap_target"):
    cur.execute(f"SELECT source_key, COUNT(*) FROM {t} GROUP BY source_key")
    print(f"{t} by source:", [tuple(r) for r in cur.fetchall()])

# leftovers of the verification (test source keys, 2096 cycles)
checks = {
    "source_registry test rows": "SELECT COUNT(*) FROM approval.source_registry WHERE source_key LIKE '[_][_]WIDE%'",
    "routing_rule test rows": "SELECT COUNT(*) FROM approval.routing_rule WHERE source_key LIKE '[_][_]WIDE%'",
    "snapshot headers (test)": "SELECT COUNT(*) FROM approval.approval_snapshot_header WHERE source_key LIKE '[_][_]WIDE%'",
    "scan_load_log (test)": "SELECT COUNT(*) FROM approval.scan_load_log WHERE source_key LIKE '[_][_]WIDE%' OR run_id LIKE 'snapshot:2096%'",
    "monthly tables *_2096*": "SELECT COUNT(*) FROM sys.tables WHERE name LIKE '%[_]2096%'",
}
for label, sql in checks.items():
    cur.execute(sql)
    print(f"leftover {label}: {cur.fetchone()[0]}")
cur.execute("SELECT source_key, source_system, [layout], active FROM approval.source_registry ORDER BY 1")
print("source_registry:", [tuple(r) for r in cur.fetchall()])
cur.execute("SELECT COUNT(*), SUM(CAST(active AS INT)) FROM approval.routing_rule")
print("routing_rule (total, active):", tuple(cur.fetchone()))
c.close()
