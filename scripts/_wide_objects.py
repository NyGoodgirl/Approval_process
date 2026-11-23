"""Read-only: sorted constraint and index names of the four wide tables + any *_v2 leftovers."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

TABLES = ["dbo.non_sap_target", "dbo.sap_target",
          "approval.approval_snapshot_non_sap", "approval.approval_snapshot_sap"]
c = connect()
cur = c.cursor()
total = 0
for t in TABLES:
    cur.execute("SELECT name, type_desc FROM sys.objects WHERE parent_object_id = OBJECT_ID(?) "
                "ORDER BY name", t)
    cons = [f"{n} [{d}]" for n, d in cur.fetchall()]
    cur.execute("SELECT name, is_unique, has_filter, type_desc FROM sys.indexes "
                "WHERE object_id = OBJECT_ID(?) AND name IS NOT NULL ORDER BY name", t)
    idx = [f"{n} [{'unique ' if u else ''}{'filtered ' if f else ''}{d}]" for n, u, f, d in cur.fetchall()]
    total += len(cons) + len(idx)
    print(f"{t}\n  constraints: {cons}\n  indexes    : {idx}")
cur.execute("SELECT COUNT(*) FROM sys.objects WHERE name LIKE '%[_]v2%' AND type NOT IN ('S','IT')")
print(f"\nobjects with _v2 in the name: {cur.fetchone()[0]}; total constraint+index entries: {total}")
c.close()
