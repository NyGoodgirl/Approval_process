"""End-to-end check of the WIDE layout: clone snapshot -> merge -> change/delete detection ->
export read -> monthly snapshot -> retention purge.

  .venv/bin/python sandbox/_verify_wide_flow.py                 # non-SAP over hr.v_non_sap_uppc
  .venv/bin/python sandbox/_verify_wide_flow.py --shape sap     # SAP over hr.v_sap_0740

Uses a private test source key (__WIDE_TEST_*) over a real hr view, into the wide snapshot and
target tables of that system. It never touches HR_POSITION or any real source and sends no card
(no Power Automate). Everything it creates is deleted at the end (also on failure).

Steps
  1. register the test source (layout=WIDE) + a routing rule
  2. clone the snapshot at "send time"            -> rows == rows of the hr view
  3. merge cycle A                                -> all rows inserted
  4. merge cycle A again                          -> nothing changes (idempotent)
  5. clone cycle B, edit one row, drop one, add one -> merge: 1 updated, 1 deleted, 2 inserted
  6. export read, mixed-layout guard, monthly snapshot, retention purge
  7. cleanup
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
import snapshot_source as ss  # noqa: E402
import target_systems as ts  # noqa: E402
import unified_load as ul  # noqa: E402
import wide_layout as wl  # noqa: E402

SHAPES = {
    "non_sap": {"sk": "__WIDE_TEST_UPPC", "system": "NON_SAP", "view": "hr.v_non_sap_uppc",
                "id_col": "scg_employee_id"},
    "sap": {"sk": "__WIDE_TEST_SAP0740", "system": "SAP", "view": "hr.v_sap_0740",
            "id_col": "personnel_number"},
}
NAME_COL = "first_name_english"      # a text column both shapes have
CYA, CYB = "2096-01", "2096-02"      # 2096 so we never collide with the 2097 cycles of older tests

_ok, _bad = [], []


def check(name, cond, detail=""):
    (_ok if cond else _bad).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {detail}")


def count(cur, sql, *p):
    cur.execute(sql, *p)
    return cur.fetchone()[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shape", choices=sorted(SHAPES), default="non_sap")
    cfg = SHAPES[ap.parse_args().shape]
    SK, SYSTEM, VIEW, ID_COL = cfg["sk"], cfg["system"], cfg["view"], cfg["id_col"]
    REQ = f"WIDE-TEST-{SK}"
    CANON = f"{SK}_CANON"            # temporary CANONICAL source used to trigger the mixed-layout guard
    TARGET, SNAP = wl.target_table(SYSTEM), wl.snapshot_table(SYSTEM)
    MONTHLY = f"dbo.{ts.snapshot_name(CYB, SYSTEM)}"   # monthly snapshot table of cycle CYB

    def cleanup(conn):
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {TARGET} WHERE source_key = ?", SK)
        cur.execute(f"DELETE r FROM {SNAP} r JOIN approval.approval_snapshot_header h "
                    "ON h.snapshot_header_id = r.snapshot_header_id WHERE h.source_key = ?", SK)
        cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key = ?", SK)
        cur.execute("DELETE FROM approval.scan_load_log WHERE source_key = ?", SK)
        cur.execute("DELETE FROM approval.scan_load_log WHERE run_id = ?", f"snapshot:{CYB}")
        cur.execute(f"IF OBJECT_ID(N'{MONTHLY}') IS NOT NULL DROP TABLE {MONTHLY}")
        cur.execute(f"IF OBJECT_ID(N'{MONTHLY}__tmp') IS NOT NULL DROP TABLE {MONTHLY}__tmp")
        cur.execute("DELETE FROM ops.source_load_status WHERE source_key = ?", SK)
        cur.execute("DELETE FROM approval.routing_rule WHERE source_key IN (?, ?)", SK, CANON)
        cur.execute("DELETE FROM approval.source_registry WHERE source_key IN (?, ?)", SK, CANON)
        conn.commit()

    conn = connect()
    cur = conn.cursor()
    cleanup(conn)  # leftovers from an earlier run
    print(f"shape={SYSTEM} view={VIEW} id_col={ID_COL}")
    try:
        # the company with the most rows in the hr view
        cur.execute(f"SELECT TOP 1 company_code, COUNT(*) FROM {VIEW} GROUP BY company_code "
                    "ORDER BY COUNT(*) DESC")
        CO, hr_rows = cur.fetchone()
        print(f"company {CO}: {hr_rows} rows in {VIEW}")
        check("hr view has at least 3 rows", hr_rows >= 3)
        ndata = len(wl.snapshot_data_columns(cur, SYSTEM))
        print(f"data columns: {ndata}")

        # 1) register
        cur.execute(
            "INSERT INTO approval.source_registry "
            "(source_key, source_system, source_table, routing_col, id_col, approval_type, "
            " active, src_view, expected_refresh_days, grace_days, [layout]) "
            "VALUES (?, ?, ?, 'company_code', ?, 'HR', 1, ?, 30, 0, 'WIDE')",
            SK, SYSTEM, VIEW, ID_COL, VIEW)
        cur.execute(
            "INSERT INTO approval.routing_rule "
            "(source_key, routing_value, approver_upn, target_table, active) "
            "VALUES (?, ?, 'wide.test@example.invalid', ?, 1)", SK, CO, TARGET.replace("[", "").replace("]", ""))
        conn.commit()

        # 2) clone at send time
        snap = ss.clone_on_send(source_key=SK, company=CO, cycle=CYA, request_id=REQ, card_version=1)
        print("  clone:", snap["status"], snap["row_count"])
        check("clone copies every hr row", snap["status"] == "CLONED" and snap["row_count"] == hr_rows,
              f"({snap['row_count']} vs {hr_rows})")
        check("count_rows matches header",
              ss.count_rows(snap["snapshot_header_id"], source_key=SK) == snap["row_count"])
        check("summary_by_status empty for WIDE", ss.summary_by_status(SK, CO, CYA, 1) == {})
        again = ss.clone_on_send(source_key=SK, company=CO, cycle=CYA, request_id=REQ, card_version=1)
        check("clone twice is a no-op", again["status"] == "ALREADY_EXISTS")

        # 3) first merge
        r1 = ul.merge_one(SK, CO, CYA, REQ, card_version=1, source_system=SYSTEM)
        print("  merge 1:", {k: r1.get(k) for k in ("result", "inserted", "updated", "deleted", "error")})
        check("merge 1 loaded all rows", r1.get("result") == "LOADED" and r1.get("inserted") == hr_rows)
        active = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND is_active=1 "
                            "AND row_state='ACTIVE'", SK)
        check("target has one active row per employee", active == hr_rows, f"({active})")
        sample = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND [{ID_COL}] "
                            f"IS NOT NULL AND [{NAME_COL}] IS NOT NULL AND row_hash IS NOT NULL", SK)
        check("data columns copied (not just keys)", sample == hr_rows, f"({sample})")

        # 4) same merge again
        r2 = ul.merge_one(SK, CO, CYA, REQ, card_version=1, source_system=SYSTEM)
        print("  merge 2:", {k: r2.get(k) for k in ("result", "inserted", "updated", "deleted", "error")})
        check("re-merge changes nothing",
              r2.get("result") == "LOADED" and (r2.get("inserted"), r2.get("updated"), r2.get("deleted")) == (0, 0, 0))

        # 5) next cycle: clone again, then edit that snapshot copy (never hr):
        #    change one employee, drop one, add one
        snap_b = ss.clone_on_send(source_key=SK, company=CO, cycle=CYB, request_id=REQ, card_version=1)
        check("cycle B clone", snap_b["status"] == "CLONED" and snap_b["row_count"] == hr_rows)
        cur.execute(f"SELECT TOP 3 snapshot_id, business_key FROM {SNAP} "
                    "WHERE snapshot_header_id = ? ORDER BY snapshot_id", snap_b["snapshot_header_id"])
        rows = cur.fetchall()
        upd_id, del_id, dup_id = rows[0][0], rows[1][0], rows[2][0]
        cur.execute(f"UPDATE {SNAP} SET [{NAME_COL}] = N'CHANGED' WHERE snapshot_id = ?", upd_id)
        cur.execute(f"DELETE FROM {SNAP} WHERE snapshot_id = ?", del_id)
        cur.execute(
            f"INSERT INTO {SNAP} (snapshot_header_id, cycle_id, source_key, company_code, card_version, "
            f" business_key, source_as_of, [{ID_COL}], [{NAME_COL}]) "
            "SELECT snapshot_header_id, cycle_id, source_key, company_code, card_version, "
            " N'NEW-EMP-1', source_as_of, N'NEW-EMP-1', N'Newbie' "
            f"FROM {SNAP} WHERE snapshot_id = ?", dup_id)
        conn.commit()  # row_count stays the same: one row dropped, one added
        r3 = ul.merge_one(SK, CO, CYB, REQ, card_version=1, source_system=SYSTEM)
        print("  merge 3:", {k: r3.get(k) for k in ("result", "inserted", "updated", "deleted", "error")})
        # updated counts the closed old version, inserted counts the new version + the new employee
        check("merge 3 loaded", r3.get("result") == "LOADED", f"({r3.get('result')} {r3.get('error')})")
        check("one employee changed, one added -> inserted 2", r3.get("inserted") == 2, f"({r3.get('inserted')})")
        check("one old version closed", r3.get("updated") == 1, f"({r3.get('updated')})")
        check("one employee marked DELETED", r3.get("deleted") == 1, f"({r3.get('deleted')})")
        check("DELETED marker keeps the employee data", count(
            cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND row_state='DELETED' "
                 f"AND is_active=1 AND deleted_at IS NOT NULL AND [{NAME_COL}] IS NOT NULL", SK) == 1)
        history = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND is_active=0", SK)
        check("history rows kept (closed versions)", history == 2, f"({history})")
        dup_active = count(cur, f"SELECT COUNT(*) FROM (SELECT business_key FROM {TARGET} "
                                "WHERE source_key=? AND is_active=1 GROUP BY business_key "
                                "HAVING COUNT(*) > 1) d", SK)
        check("never two active versions of one employee", dup_active == 0)

        # 6a) data for the card's "View records" button comes from the wide snapshot
        import sharepoint_export as sx
        xcols, xrows = sx._read_snapshot_rows(conn, SK, CO, CYB)
        # company_code + data columns, minus the sensitive ones the export leaves out
        expected_cols = 1 + len(sx.visible_columns(wl.snapshot_data_columns(cur, SYSTEM)))
        check("export reads the wide snapshot", len(xrows) == hr_rows and len(xcols) == expected_cols,
              f"({len(xrows)} rows, {len(xcols)} cols, expected {expected_cols})")

        # 6b) monthly snapshot of the wide target
        import snapshot_unified as su
        if count(cur, f"SELECT COUNT(*) FROM sys.tables WHERE name = '{MONTHLY.split('.')[1]}'"):
            raise SystemExit(f"{MONTHLY} already exists, refusing to touch it")
        # a CANONICAL source with an active rule next to the WIDE one must make the snapshot refuse
        cur.execute(
            "INSERT INTO approval.source_registry (source_key, source_system, source_table, "
            " routing_col, id_col, approval_type, active) VALUES (?, ?, 'dbo.x', 'company_code', 'id', 'HR', 1)",
            CANON, SYSTEM)
        cur.execute("INSERT INTO approval.routing_rule (source_key, routing_value, approver_upn, "
                    "target_table, active) VALUES (?, 'ZZ', 'wide.test@example.invalid', 'dbo.x', 1)", CANON)
        conn.commit()
        blocked = su.snapshot(CYB, force=True, system=SYSTEM)
        check("mixed WIDE + CANONICAL snapshot is refused", blocked.get("result") == "SNAPSHOT_BLOCKED"
              and blocked.get("reason") == "mixed_layouts", f"({blocked.get('result')})")
        cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ?", CANON)
        cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", CANON)
        conn.commit()
        # rows of other real WIDE sources already in the target are part of the snapshot too
        others = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key <> ? AND is_active = 1", SK)
        mres = su.snapshot(CYB, force=True, system=SYSTEM)
        print("  monthly:", {k: mres.get(k) for k in ("result", "table", "row_count", "active_count")},
              f"(other sources: {others})")
        check("monthly snapshot made", mres.get("result") == "SNAPSHOT", f"({mres.get('result')})")
        # active rows = originals - changed old - deleted old + changed new + new employee
        #               + DELETED marker (still is_active=1) = originals + 1
        check("monthly snapshot copies every active row", mres.get("row_count") == hr_rows + 1 + others,
              f"({mres.get('row_count')} vs {hr_rows + 1 + others})")
        tcols = count(cur, f"SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID('{TARGET}')")
        mcols = count(cur, f"SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID('{MONTHLY}')")
        check("monthly snapshot has target columns (no row_sk) + snapshot_cycle/taken_at",
              mcols == tcols - 1 + 2, f"({mcols} vs {tcols})")
        mpk = count(cur, f"SELECT COUNT(*) FROM sys.key_constraints WHERE parent_object_id = "
                         f"OBJECT_ID('{MONTHLY}') AND type = 'PK'")
        check("monthly snapshot has its primary key", mpk == 1)

        # 6c) retention: header + wide rows are purged without an FK error.
        #     Confined to the test source by replacing the lifecycle test, so real snapshots stay.
        import retention_purge as rp
        cur.execute("UPDATE approval.approval_snapshot_header SET captured_at = "
                    "DATEADD(DAY, -400, captured_at) WHERE source_key = ?", SK)
        conn.commit()
        rp._snapshot_lifecycle_predicate = lambda: f"h.source_key = N'{SK}'"
        pres = rp._purge_snapshot(conn, days=365, batch_size=100, max_batches=0, dry_run=False)
        print("  purge:", pres)
        left_hdr = count(cur, "SELECT COUNT(*) FROM approval.approval_snapshot_header WHERE source_key=?", SK)
        left_rows = count(cur, f"SELECT COUNT(*) FROM {SNAP} WHERE source_key = ?", SK)
        check("purge removed test headers and wide rows", pres["deleted"] == 2 and left_hdr == 0
              and left_rows == 0, f"(deleted={pres['deleted']} hdr={left_hdr} rows={left_rows})")

        # 7) closing a company: closed_from_cycle set -> the closure marks every ACTIVE row DELETED
        cur.execute("UPDATE approval.routing_rule SET closed_from_cycle = '2096-03' "
                    "WHERE source_key = ? AND routing_value = ?", SK, CO)
        conn.commit()
        closed = ul.run_closures("2096-03", system=SYSTEM)
        mine = [x for x in closed if x.get("source_key") == SK]
        check("closure ran for the test company", len(mine) == 1 and mine[0].get("result") == "CLOSED",
              f"({mine})")
        act = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND is_active=1 "
                         "AND row_state='ACTIVE'", SK)
        dele = count(cur, f"SELECT COUNT(*) FROM {TARGET} WHERE source_key=? AND is_active=1 "
                          "AND row_state='DELETED'", SK)
        check("closure leaves no ACTIVE row", act == 0, f"({act})")
        # every current employee gets a DELETED marker, plus the one deleted in step 5
        check("closure marks every employee DELETED", dele == hr_rows + 1, f"({dele} vs {hr_rows + 1})")
        again = [x for x in ul.run_closures("2096-03", system=SYSTEM) if x.get("source_key") == SK]
        check("closing twice does nothing", again == [], f"({again})")
        import send_monthly as sm
        to_send, skipped = sm.plan_sends(
            [{"source_key": SK, "routing_value": CO, "closed_from_cycle": "2096-03"}], set(), "2096-03")
        check("a closed company is skipped by the monthly send", to_send == [] and len(skipped) == 1,
              f"({to_send} {skipped})")
    finally:
        cleanup(conn)
        leftover = count(conn.cursor(), f"SELECT COUNT(*) FROM {TARGET} WHERE source_key = ?", SK)
        print(f"cleanup done, leftover target rows: {leftover}")
        conn.close()

    print(f"\n{len(_ok)} passed, {len(_bad)} failed")
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
