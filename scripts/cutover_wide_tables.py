"""Switch the wide tables to their final names, in one transaction.

  before                                    after
  dbo.non_sap_target      (7 columns)   ->  dbo.non_sap_target_old7
  dbo.sap_target          (7 columns)   ->  dbo.sap_target_old7
  dbo.non_sap_target_v2   (wide)        ->  dbo.non_sap_target
  dbo.sap_target_v2       (wide)        ->  dbo.sap_target
  approval.approval_snapshot_non_sap_v2 ->  approval.approval_snapshot_non_sap
  approval.approval_snapshot_sap_v2     ->  approval.approval_snapshot_sap

  py scripts/cutover_wide_tables.py --delete-hr-position --dry-run
  py scripts/cutover_wide_tables.py --delete-hr-position
  py scripts/cutover_wide_tables.py --rollback            # put everything back

Refuses to run when: a CANONICAL source still has an active routing rule, the old tables hold rows
of any source other than HR_POSITION, a target name is already taken, or the tables are not what
they should be. With --delete-hr-position the HR_POSITION test rows of the old tables are deleted
inside the same transaction, so a failure restores them.

Constraint and index names keep their _v2 suffix (a rename of a table does not rename them).
Update src/wide_layout.py TABLES and src/target_systems.py SYSTEMS to match (this script prints it).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

# (current name, name it gets)
OLD_TO_OLD7 = [("dbo.non_sap_target", "non_sap_target_old7"), ("dbo.sap_target", "sap_target_old7")]
V2_TO_FINAL = [("dbo.non_sap_target_v2", "non_sap_target"), ("dbo.sap_target_v2", "sap_target"),
               ("approval.approval_snapshot_non_sap_v2", "approval_snapshot_non_sap"),
               ("approval.approval_snapshot_sap_v2", "approval_snapshot_sap")]


def exists(cur, name):
    cur.execute("SELECT OBJECT_ID(?, N'U')", name)
    return cur.fetchone()[0] is not None


def has_col(cur, table, col):
    cur.execute("SELECT COL_LENGTH(?, ?)", table, col)
    return cur.fetchone()[0] is not None


def rename(cur, old, new_short):
    cur.execute("EXEC sp_rename ?, ?", old, new_short)


def forward(cur, delete_hr: bool, dry: bool) -> None:
    # 1) preconditions
    cur.execute("SELECT COUNT(*) FROM approval.routing_rule r JOIN approval.source_registry g "
                "ON g.source_key = r.source_key WHERE r.active = 1 AND g.[layout] = 'CANONICAL'")
    n = cur.fetchone()[0]
    if n:
        raise SystemExit(f"STOP: {n} active routing rule(s) still use a CANONICAL source")
    for old, _ in OLD_TO_OLD7:
        if not exists(cur, old) or not has_col(cur, old, "record_name"):
            raise SystemExit(f"STOP: {old} is not the old 7-column table")
        sch, name = old.split(".")
        if exists(cur, f"{sch}.{name}_old7"):
            raise SystemExit(f"STOP: {sch}.{name}_old7 already exists")
        cur.execute(f"SELECT source_key, COUNT(*) FROM {old} GROUP BY source_key")
        others = [(k, c) for k, c in cur.fetchall() if k != "HR_POSITION"]
        if others:
            raise SystemExit(f"STOP: {old} holds rows of other sources: {others}")
        cur.execute(f"SELECT COUNT(*) FROM {old}")
        rows = cur.fetchone()[0]
        print(f"{old}: {rows} rows, all HR_POSITION" + ("" if delete_hr or rows == 0 else "  (kept in _old7)"))
    for v2, final in V2_TO_FINAL:
        if not exists(cur, v2):
            raise SystemExit(f"STOP: {v2} does not exist")
        sch = v2.split(".")[0]
        if exists(cur, f"{sch}.{final}") and not any(final == o[0].split(".")[1] for o in OLD_TO_OLD7):
            raise SystemExit(f"STOP: {sch}.{final} is already taken")
    if dry:
        print("[DRY-RUN] checks passed, nothing changed")
        return

    # 2) the changes (caller commits or rolls back)
    if delete_hr:
        for old, _ in OLD_TO_OLD7:
            cur.execute(f"DELETE FROM {old} WHERE source_key = 'HR_POSITION'")
            print(f"deleted {cur.rowcount} HR_POSITION rows from {old}")
    for old, new_short in OLD_TO_OLD7:
        rename(cur, old, new_short)
    for v2, final in V2_TO_FINAL:
        rename(cur, v2, final)

    # 3) result check
    for _, new_short in OLD_TO_OLD7:
        assert exists(cur, f"dbo.{new_short}") and has_col(cur, f"dbo.{new_short}", "record_name")
    for t in ("dbo.non_sap_target", "dbo.sap_target"):
        assert exists(cur, t) and not has_col(cur, t, "record_name") and has_col(cur, t, "row_hash")
    for t in ("approval.approval_snapshot_non_sap", "approval.approval_snapshot_sap"):
        assert exists(cur, t) and not has_col(cur, t, "record_name")


def backward(cur) -> None:
    for old, new_short in OLD_TO_OLD7:
        sch, name = old.split(".")
        cur_old7 = f"{sch}.{new_short}"
        if not exists(cur, cur_old7):
            raise SystemExit(f"STOP: {cur_old7} not found, nothing to roll back")
    for v2, final in V2_TO_FINAL:
        sch, v2name = v2.split(".")
        if not exists(cur, f"{sch}.{final}"):
            raise SystemExit(f"STOP: {sch}.{final} not found")
        rename(cur, f"{sch}.{final}", v2name)
    for old, new_short in OLD_TO_OLD7:
        sch, name = old.split(".")
        rename(cur, f"{sch}.{new_short}", name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--delete-hr-position", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()
    try:
        if a.rollback:
            backward(cur)
            print("rolled back the renames (deleted rows are not restored)")
        else:
            forward(cur, a.delete_hr_position, a.dry_run)
        if a.dry_run:
            conn.rollback()
        else:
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
