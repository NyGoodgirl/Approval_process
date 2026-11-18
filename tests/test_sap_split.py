"""ทดสอบการแยกปลายทาง SAP / NON_SAP (dbo.sap_target_old7 vs dbo.non_sap_target_old7).

ใช้ source สังเคราะห์ 3 ตัว ครอบ 3 วิธีกำหนดระบบของบริษัท:
  N  registry=NON_SAP, rule ไม่ตั้ง           -> non_sap_target
  S  registry=NON_SAP, rule=SAP (rule ทับ)     -> sap_target
  R  registry=SAP,     rule ไม่ตั้ง (fallback) -> sap_target

ครอบ:
  1 routed_by_system      N เข้า non_sap_target, S/R เข้า sap_target และ source_system ตรงกัน
  2 no_cross              ไม่ปนข้ามตาราง (N ไม่อยู่ใน sap_target, S/R ไม่อยู่ใน non_sap_target)
  3 snapshots_separate    ได้ NON_SAP_<yyyyMM> กับ SAP_<yyyyMM> แยกกัน เนื้อหาตรงกับตารางของตัวเอง
  4 idempotent_rerun      รันซ้ำ cycle เดิมไม่เพิ่มแถว
  5 delete_tracked_in_sap source หายแถว -> DELETED marker อยู่ใน sap_target เท่านั้น
  6 bad_system_rejected   ค่าระบบที่ไม่รองรับถูกปฏิเสธ ไม่แตะตารางไหน
  7 sap_check_constraint  sap_target ไม่รับแถว source_system ที่ไม่ใช่ SAP

รัน: py tests/test_sap_split.py
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
from _ict import now_ict_naive  # noqa: E402
import scan_unified as su  # noqa: E402
import snapshot_source as ss  # noqa: E402
import target_systems as ts  # noqa: E402
import unified_load as ul  # noqa: E402

SN, SS_, SR = "ZZSPLIT_N", "ZZSPLIT_S", "ZZSPLIT_R"
ZN, ZS, ZR = "ZZSPN", "ZZSPS", "ZZSPR"
C1, C2 = "2095-01", "2095-02"
_KEYS = (SN, SS_, SR)

_PASS, _FAIL = [], []
_DEACT = []


def _check(name, cond, detail=""):
    (_PASS if cond else _FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {'' if cond else detail}")


def _cleanup(conn):
    cur = conn.cursor()
    for mm in range(1, 13):
        for prefix in ("NON_SAP", "SAP"):
            nm = f"{prefix}_2095{mm:02d}"
            cur.execute(f"IF OBJECT_ID('[dbo].[{nm}]') IS NOT NULL DROP TABLE [dbo].[{nm}]")
            cur.execute(f"IF OBJECT_ID('[dbo].[{nm}__tmp]') IS NOT NULL DROP TABLE [dbo].[{nm}__tmp]")
    for tbl in ("dbo.non_sap_target_old7", "dbo.sap_target_old7"):
        cur.execute(f"DELETE FROM {tbl} WHERE source_key IN (?, ?, ?)", *_KEYS)
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id = r.snapshot_header_id "
                "WHERE h.source_key IN (?, ?, ?)", *_KEYS)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key IN (?, ?, ?)", *_KEYS)
    cur.execute("DELETE FROM [ops].[source_load_status] WHERE source_key IN (?, ?, ?)", *_KEYS)
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key IN (?, ?, ?) OR cycle_id LIKE '2095-%'", *_KEYS)
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id LIKE '2095-%' OR request_id LIKE 'zzsp-%'")
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code IN (?, ?)", ZN, ZR)
    cur.execute("DELETE FROM dbo.ods_source_c WHERE company_code = ?", ZS)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key IN (?, ?, ?)", *_KEYS)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key IN (?, ?, ?)", *_KEYS)
    conn.commit()


def _setup(conn):
    cur = conn.cursor()
    # ปิดกฎจริงของบริษัทอื่น (ทุกระบบ) ชั่วคราว ให้ guard ของ snapshot เห็นเฉพาะของเทสต์
    cur.execute("SELECT source_key, routing_value FROM approval.routing_rule "
                "WHERE active = 1 AND source_key NOT IN (?, ?, ?)", *_KEYS)
    _DEACT.extend((r[0], r[1]) for r in cur.fetchall())
    for sk, rv in _DEACT:
        cur.execute("UPDATE approval.routing_rule SET active = 0 WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()

    for sk, system, view in ((SN, "NON_SAP", "dbo.ods_source_b"),
                             (SS_, "NON_SAP", "dbo.ods_source_c"),
                             (SR, "SAP", "dbo.ods_source_b")):
        cur.execute(
            "INSERT INTO approval.source_registry "
            "(source_key, source_system, source_table, routing_col, id_col, approval_type, active, "
            " src_view, expected_refresh_days, grace_days) "
            "VALUES (?, ?, 'dbo.x', 'company_code', 'business_key', 'HR', 1, ?, 30, 0)", sk, system, view)
    # (source, company, rule.source_system, target_table)
    for sk, rv, rule_sys, target in ((SN, ZN, None, "dbo.non_sap_target_old7"),
                                     (SS_, ZS, "SAP", "dbo.sap_target_old7"),
                                     (SR, ZR, None, "dbo.sap_target_old7")):
        cur.execute("INSERT INTO approval.routing_rule "
                    "(source_key, routing_value, approver_upn, target_table, source_system, active) "
                    "VALUES (?, ?, 'a@x', ?, ?, 1)", sk, rv, target, rule_sys)
    ins_b = ("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, "
             "effective_date, attributes_json, source_as_of) VALUES (?, ?, ?, ?, '2095-01-01', '{}', "
             "DATEADD(HOUR, 7, SYSUTCDATETIME()))")
    ins_c = ins_b.replace("ods_source_b", "ods_source_c")
    for co in (ZN, ZR):
        cur.execute(ins_b, co, "B1", "Alpha", "Active")
        cur.execute(ins_b, co, "B2", "Beta", "Active")
    for bk, nm in (("C1", "Fin"), ("C2", "HR"), ("C3", "Ops")):
        cur.execute(ins_c, ZS, bk, nm, "Open")
    conn.commit()


def _restore(conn):
    cur = conn.cursor()
    for sk, rv in _DEACT:
        cur.execute("UPDATE approval.routing_rule SET active = 1 WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    _DEACT.clear()


def _approve(conn, cycle, req, source_key, company, system):
    """APPROVED row stamped with the system the approver saw, plus the send-time snapshot."""
    cur = conn.cursor()
    resp = now_ict_naive() - timedelta(days=1)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, ?, 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, req, system, source_key, company, resp)
    conn.commit()
    ss.clone_on_send(source_key=source_key, company=company, cycle=cycle, request_id=req, card_version=1)


def _count(conn, table, source_key=None, active_only=True):
    cur = conn.cursor()
    sql = f"SELECT COUNT(*) FROM {table} WHERE 1=1"
    args = []
    if source_key:
        sql += " AND source_key = ?"; args.append(source_key)
    if active_only:
        sql += " AND is_active = 1 AND row_state = 'ACTIVE'"
    cur.execute(sql, *args)
    return cur.fetchone()[0]


def _systems_in(conn, table, source_key):
    cur = conn.cursor()
    cur.execute(f"SELECT DISTINCT source_system FROM {table} WHERE source_key = ?", source_key)
    return {r[0] for r in cur.fetchall()}


def main() -> int:
    conn = connect()
    try:
        _cleanup(conn)
        _setup(conn)

        _approve(conn, C1, "zzsp-n", SN, ZN, "NON_SAP")
        _approve(conn, C1, "zzsp-s", SS_, ZS, "SAP")
        _approve(conn, C1, "zzsp-r", SR, ZR, "SAP")
        r1 = su.scan_unified(C1)

        results = {m["source_key"]: m["result"] for m in r1["merged"]}
        _check("all_loaded", results == {SN: "LOADED", SS_: "LOADED", SR: "LOADED"}, f"({results})")

        # 1) ถูกเส้นทาง + source_system ตรง
        n_in_ns, s_in_sap, r_in_sap = (_count(conn, "dbo.non_sap_target_old7", SN),
                                       _count(conn, "dbo.sap_target_old7", SS_),
                                       _count(conn, "dbo.sap_target_old7", SR))
        _check("routed_by_system", (n_in_ns, s_in_sap, r_in_sap) == (2, 3, 2),
               f"(N->non_sap={n_in_ns}, S->sap={s_in_sap}, R->sap={r_in_sap})")
        _check("system_column_matches",
               _systems_in(conn, "dbo.non_sap_target_old7", SN) == {"NON_SAP"}
               and _systems_in(conn, "dbo.sap_target_old7", SS_) == {"SAP"}
               and _systems_in(conn, "dbo.sap_target_old7", SR) == {"SAP"})

        # 2) ไม่ปนข้ามตาราง
        cross = (_count(conn, "dbo.sap_target_old7", SN, False),
                 _count(conn, "dbo.non_sap_target_old7", SS_, False),
                 _count(conn, "dbo.non_sap_target_old7", SR, False))
        _check("no_cross", cross == (0, 0, 0), f"(N in sap, S in non_sap, R in non_sap = {cross})")

        # 3) snapshot แยกกัน ตรงกับตารางของตัวเอง
        cur = conn.cursor()
        snaps = r1.get("snapshots") or {}
        ok_results = (snaps.get("NON_SAP", {}).get("result") == "SNAPSHOT"
                      and snaps.get("SAP", {}).get("result") == "SNAPSHOT")
        _check("snapshots_made", ok_results, f"({ {k: v.get('result') for k, v in snaps.items()} })")
        if ok_results:
            ns_name, sap_name = ts.snapshot_name(C1, "NON_SAP"), ts.snapshot_name(C1, "SAP")
            cur.execute(f"SELECT COUNT(*) FROM [dbo].[{ns_name}]"); ns_rows = cur.fetchone()[0]
            cur.execute(f"SELECT COUNT(*) FROM [dbo].[{sap_name}]"); sap_rows = cur.fetchone()[0]
            cur.execute(f"SELECT DISTINCT source_key FROM [dbo].[{ns_name}] WHERE source_key LIKE 'ZZSPLIT%'")
            ns_keys = {r[0] for r in cur.fetchall()}
            cur.execute(f"SELECT DISTINCT source_key FROM [dbo].[{sap_name}] WHERE source_key LIKE 'ZZSPLIT%'")
            sap_keys = {r[0] for r in cur.fetchall()}
            _check("snapshots_separate",
                   ns_keys == {SN} and sap_keys == {SS_, SR}
                   and ns_rows == _count(conn, "dbo.non_sap_target_old7")
                   and sap_rows == _count(conn, "dbo.sap_target_old7", None, True),
                   f"(NON_SAP keys={ns_keys} rows={ns_rows}; SAP keys={sap_keys} rows={sap_rows})")

        # 4) รันซ้ำไม่เพิ่มแถว
        before = (_count(conn, "dbo.non_sap_target_old7", SN, False), _count(conn, "dbo.sap_target_old7", SS_, False),
                  _count(conn, "dbo.sap_target_old7", SR, False))
        r1b = su.scan_unified(C1, do_snapshot=False)
        after = (_count(conn, "dbo.non_sap_target_old7", SN, False), _count(conn, "dbo.sap_target_old7", SS_, False),
                 _count(conn, "dbo.sap_target_old7", SR, False))
        _check("idempotent_rerun", r1b["scanned"] == 0 and before == after, f"(scanned={r1b['scanned']}, {before}->{after})")

        # 5) การลบถูกติดตามในตารางของระบบนั้น
        cur.execute("DELETE FROM dbo.ods_source_c WHERE company_code = ? AND business_key = 'C3'", ZS)
        conn.commit()
        _approve(conn, C2, "zzsp-s2", SS_, ZS, "SAP")
        su.scan_unified(C2, do_snapshot=False)
        cur.execute("SELECT COUNT(*) FROM dbo.sap_target_old7 WHERE source_key = ? AND business_key = 'C3' "
                    "AND is_active = 1 AND row_state = 'DELETED' AND source_system = 'SAP'", SS_)
        deleted_in_sap = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM dbo.non_sap_target_old7 WHERE source_key = ? AND row_state = 'DELETED'", SS_)
        deleted_in_nonsap = cur.fetchone()[0]
        _check("delete_tracked_in_sap", deleted_in_sap == 1 and deleted_in_nonsap == 0,
               f"(DELETED in sap={deleted_in_sap}, in non_sap={deleted_in_nonsap})")

        # 6) ค่าระบบที่ไม่รองรับ
        try:
            ts.normalize("XYZ"); raised = False
        except ValueError:
            raised = True
        pre = (_count(conn, "dbo.non_sap_target_old7", None, False), _count(conn, "dbo.sap_target_old7", None, False))
        bad = ul.merge_one(SN, ZN, C2, request_id="zzsp-bad", card_version=1, source_system="XYZ")
        post = (_count(conn, "dbo.non_sap_target_old7", None, False), _count(conn, "dbo.sap_target_old7", None, False))
        _check("bad_system_rejected", raised and bad.get("result") == "FAILED_EXCEPTION" and pre == post,
               f"(raised={raised}, result={bad.get('result')}, {pre}->{post})")

        # 7) sap_target รับเฉพาะ source_system = 'SAP'
        try:
            cur.execute(
                "INSERT INTO dbo.sap_target_old7 (source_key, company_code, business_key, row_hash, valid_from, "
                "is_active, row_state, source_system, cycle_id, request_id, load_batch_key, loaded_at) "
                "VALUES (?, ?, 'X', 0x00, DATEADD(HOUR, 7, SYSUTCDATETIME()), 0, 'ACTIVE', 'NON_SAP', ?, 'zzsp-x', "
                "'zzsp-x', DATEADD(HOUR, 7, SYSUTCDATETIME()))", SS_, ZS, C1)
            conn.commit(); blocked = False
        except Exception:
            conn.rollback(); blocked = True
        _check("sap_check_constraint", blocked, "(sap_target รับ source_system='NON_SAP' ได้)")
    finally:
        try:
            _restore(conn)
            _cleanup(conn)
        finally:
            conn.close()

    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
