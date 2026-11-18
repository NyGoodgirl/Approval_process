"""Drop the "_v2" suffix from constraint and index names of the four wide tables.

  py scripts/rename_v2_constraints.py --dry-run
  py scripts/rename_v2_constraints.py

Tables: dbo.non_sap_target, dbo.sap_target, approval.approval_snapshot_non_sap,
approval.approval_snapshot_sap. The names were generated while the tables were still called *_v2
and a table rename does not rename them.

Constraint names are unique per schema. When the plain name is already used by a constraint of an
old *_old7 table (for example PK_non_sap_target), that old one is renamed to <name>_old7 first.
If the plain name is used by anything else, the script stops. Everything runs in one transaction.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

TABLES = ["dbo.non_sap_target", "dbo.sap_target",
          "approval.approval_snapshot_non_sap", "approval.approval_snapshot_sap"]
OLD7 = {"dbo.non_sap_target_old7", "dbo.sap_target_old7"}


def strip_v2(name: str) -> str:
    return name.replace("_v2", "", 1)


def plan(cur):
    constraints, indexes = [], []
    for t in TABLES:
        schema = t.split(".")[0]
        cur.execute(
            "SELECT o.name, o.type_desc FROM sys.objects o "
            "WHERE o.parent_object_id = OBJECT_ID(?) AND o.name LIKE '%[_]v2%' ORDER BY o.name", t)
        for name, tdesc in cur.fetchall():
            constraints.append((schema, t, name, strip_v2(name), tdesc))
        # plain indexes (PK / unique constraints are renamed as objects above)
        cur.execute(
            "SELECT i.name FROM sys.indexes i WHERE i.object_id = OBJECT_ID(?) AND i.name LIKE '%[_]v2%' "
            "AND i.is_primary_key = 0 AND i.is_unique_constraint = 0 ORDER BY i.name", t)
        for (name,) in cur.fetchall():
            indexes.append((schema, t, name, strip_v2(name)))
    return constraints, indexes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()
    try:
        constraints, indexes = plan(cur)
        if not constraints and not indexes:
            print("nothing to rename (no *_v2 names left)")
            return 0

        # name clashes for constraints: same schema, different object
        pre = []   # (schema, old_parent, name_in_use, new_name_for_it)
        for schema, table, old, new, _ in constraints:
            cur.execute("SELECT o.name, OBJECT_SCHEMA_NAME(o.parent_object_id) + '.' + OBJECT_NAME(o.parent_object_id) "
                        "FROM sys.objects o WHERE o.name = ? AND SCHEMA_NAME(o.schema_id) = ?", new, schema)
            row = cur.fetchone()
            if row is None:
                continue
            holder = row[1]
            if holder in OLD7:
                pre.append((schema, holder, new, f"{new}_old7"))
            else:
                raise SystemExit(f"STOP: {schema}.{new} is used by {holder}, not an old7 table")
        for schema, table, old, new in indexes:
            cur.execute("SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(?) AND name = ?", table, new)
            if cur.fetchone():
                raise SystemExit(f"STOP: index {new} already exists on {table}")

        print("old7 constraints that must step aside:")
        for schema, holder, name, newname in pre:
            print(f"  {schema}.{name} ({holder}) -> {newname}")
        print("constraints:")
        for schema, table, old, new, tdesc in constraints:
            print(f"  {schema}.{old} -> {new}   [{tdesc}]")
        print("indexes:")
        for schema, table, old, new in indexes:
            print(f"  {table}.{old} -> {new}")
        if a.dry_run:
            print("[DRY-RUN] nothing changed")
            conn.rollback()
            return 0

        for schema, holder, name, newname in pre:
            cur.execute("EXEC sp_rename ?, ?, 'OBJECT'", f"{schema}.{name}", newname)
        for schema, table, old, new, _ in constraints:
            cur.execute("EXEC sp_rename ?, ?, 'OBJECT'", f"{schema}.{old}", new)
        for schema, table, old, new in indexes:
            cur.execute("EXEC sp_rename ?, ?, 'INDEX'", f"{table}.{old}", new)

        left_c, left_i = plan(cur)
        if left_c or left_i:
            raise SystemExit(f"STOP: still has _v2 names: {[c[2] for c in left_c] + [i[2] for i in left_i]}")
        conn.commit()
        print("committed")
        return 0
    except BaseException:
        conn.rollback()
        print("nothing changed (rolled back)")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
