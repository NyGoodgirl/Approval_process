"""Verify stages of the end-to-end run against the database (read-only).

  py scripts/_e2e_verify.py snapshot 2026-12      # approval snapshot == hr view (every column)
  py scripts/_e2e_verify.py target 2026-12        # target active rows == approved snapshot (every column)
  py scripts/_e2e_verify.py monthly 2026-12       # NON_SAP_/SAP_ yyyyMM table == target active rows
"""
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts")); sys.path.insert(0, str(_ROOT / "src"))
from _db import connect
import wide_layout as wl

stage, cycle = sys.argv[1], sys.argv[2]
yyyymm = cycle.replace("-", "")
conn = connect(); cur = conn.cursor()
bad = []

def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name, info)
    if not ok:
        bad.append(name)

def n(sql, *p):
    cur.execute(sql, *p)
    return cur.fetchone()[0]

cur.execute("SELECT source_key, routing_value, source_system, card_version, status FROM approval.approval_status "
            "WHERE cycle_id=? AND source_key<>'HR_POSITION' ORDER BY source_key", cycle)
cards = cur.fetchall()
for sk, co, system, cv, status in cards:
    cfg = wl.get_source_cfg(cur, sk)
    typed = wl.snapshot_data_columns_typed(cur, system)
    cols = [c for c, _ in typed]
    # unify collations so EXCEPT works across the hr view, snapshot and target (text columns only)
    col_sql = ", ".join(f"[{c}] COLLATE Latin1_General_100_CS_AS AS [{c}]" if t in ("nvarchar", "varchar") else f"[{c}]" for c, t in typed)
    snap = wl.snapshot_table(system); tgt = wl.target_table(system)
    coll = "COLLATE Latin1_General_100_CS_AS"
    if stage == "snapshot":
        cur.execute(f"SELECT snapshot_header_id,row_count FROM approval.approval_snapshot_header "
                    f"WHERE cycle_id=? AND source_key=? AND company_code=? AND card_version=?", cycle, sk, co, cv)
        h = cur.fetchone()
        view_n = n(f"SELECT COUNT(*) FROM {cfg['src_view']} WHERE company_code=?", co)
        snap_n = n(f"SELECT COUNT(*) FROM {snap} WHERE snapshot_header_id=?", h[0])
        check(f"{sk} snapshot rows == view rows == header.row_count", snap_n == view_n == h[1], f"{snap_n}/{view_n}/{h[1]}")
        # every column equal both ways (NULL-safe via EXCEPT)
        a = n(f"SELECT COUNT(*) FROM (SELECT {col_sql} FROM {cfg['src_view']} WHERE company_code=? "
              f"EXCEPT SELECT {col_sql} FROM {snap} WHERE snapshot_header_id=?) x", co, h[0])
        b = n(f"SELECT COUNT(*) FROM (SELECT {col_sql} FROM {snap} WHERE snapshot_header_id=? "
              f"EXCEPT SELECT {col_sql} FROM {cfg['src_view']} WHERE company_code=?) x", h[0], co)
        check(f"{sk} snapshot data identical to hr view (all {len(cols)} columns)", a == 0 and b == 0, f"view-snap={a} snap-view={b}")
    elif stage == "target" and status == "APPROVED":
        cur.execute(f"SELECT snapshot_header_id FROM approval.approval_snapshot_header "
                    f"WHERE cycle_id=? AND source_key=? AND company_code=? AND card_version=?", cycle, sk, co, cv)
        h = cur.fetchone()[0]
        t_n = n(f"SELECT COUNT(*) FROM {tgt} WHERE source_key=? AND company_code=? AND is_active=1 AND row_state='ACTIVE'", sk, co)
        s_n = n(f"SELECT COUNT(*) FROM {snap} WHERE snapshot_header_id=?", h)
        check(f"{sk} target active rows == approved snapshot rows", t_n == s_n, f"{t_n}/{s_n}")
        a = n(f"SELECT COUNT(*) FROM (SELECT {col_sql} FROM {snap} WHERE snapshot_header_id=? "
              f"EXCEPT SELECT {col_sql} FROM {tgt} WHERE source_key=? AND company_code=? AND is_active=1) x", h, sk, co)
        b = n(f"SELECT COUNT(*) FROM (SELECT {col_sql} FROM {tgt} WHERE source_key=? AND company_code=? AND is_active=1 "
              f"EXCEPT SELECT {col_sql} FROM {snap} WHERE snapshot_header_id=?) x", sk, co, h)
        check(f"{sk} target data identical to snapshot (all {len(cols)} columns)", a == 0 and b == 0, f"snap-tgt={a} tgt-snap={b}")
        dup = n(f"SELECT COUNT(*) FROM (SELECT business_key FROM {tgt} WHERE source_key=? AND company_code=? AND is_active=1 "
                f"GROUP BY business_key HAVING COUNT(*)>1) d", sk, co)
        check(f"{sk} no duplicate active business_key", dup == 0, str(dup))

if stage == "monthly":
    for system, prefix in (("NON_SAP", "NON_SAP_"), ("SAP", "SAP_")):
        name = f"{prefix}{yyyymm}"
        exists = n("SELECT COUNT(*) FROM sys.tables WHERE name=?", name)
        check(f"{name} exists", exists == 1)
        if not exists:
            continue
        tgt = wl.target_table(system)
        s_n = n(f"SELECT COUNT(*) FROM dbo.[{name}]")
        t_n = n(f"SELECT COUNT(*) FROM {tgt} WHERE is_active=1")
        check(f"{name} rows == {tgt} is_active=1 rows", s_n == t_n, f"{s_n}/{t_n}")
        typed = wl.snapshot_data_columns_typed(cur, system)
        col_sql = ", ".join(f"[{c}] COLLATE Latin1_General_100_CS_AS AS [{c}]" if t in ("nvarchar", "varchar") else f"[{c}]" for c, t in typed)
        a = n(f"SELECT COUNT(*) FROM (SELECT source_key, company_code, business_key, {col_sql} FROM {tgt} WHERE is_active=1 "
              f"EXCEPT SELECT source_key, company_code, business_key, {col_sql} FROM dbo.[{name}]) x")
        check(f"{name} data identical to target (all columns)", a == 0, str(a))
        cur.execute(f"SELECT source_key, company_code, COUNT(*) FROM dbo.[{name}] GROUP BY source_key, company_code ORDER BY 1,2")
        print("     per company:", [tuple(r) for r in cur.fetchall()])

print("\nFAILED: " + ", ".join(bad) if bad else "\nALL PASS")
sys.exit(1 if bad else 0)
