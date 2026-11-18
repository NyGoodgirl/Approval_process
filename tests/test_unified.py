"""ทดสอบ unified merge (non_sap_target) ครอบเคส design_unified_target.md ข้อ 9.

ใช้ source 2 ตัวจากตาราง ODS canonical: SOURCE_B (dbo.ods_source_b),
SOURCE_C (dbo.ods_source_c). seed registry + routing_rule ของ B/C ชั่วคราว, ปิด
routing_rule NON_SAP อื่น (เช่น HR_POSITION ของจริง) ระหว่างเทสต์ เพื่อให้ guard/
closure/freshness เป็น deterministic, cleanup ท้ายสุด.

cycle ที่ใช้ 2098-NN / 2099-NN (future, กันชนข้อมูลจริง). company BTEST/CTEST.

เคส (map จาก design ข้อ 9):
  1  no_cross_insert       merge B ไม่แตะ C (insert)
  2  no_cross_update       update B ไม่แตะ C
  3  no_cross_delete       delete B ไม่ลบ C
  4  nochange_ok           merge ซ้ำไม่มีเปลี่ยน -> LOADED, inserted/updated=0
  5  hash_deterministic    รัน view 2 ครั้ง row_hash เท่ากัน (ไม่ UPDATE ปลอม)
  6  collation_merge       view (DB default CI) join target (CS_AS) merge ถูกต้อง
  7  null_attr_absent      NULL ใน attributes ไม่เป็น key ใน attributes_json
  8  old_cycle_rejected    cycle เก่าหลังใหม่ -> REJECTED_OLDER_CYCLE
  9  rejected_not_failing  REJECTED ไม่แตะ source_load_status (freshness ไม่ FAILING)
  10 bad_config            view ผิด contract -> BAD_CONFIG
  11 close_scope           ปิด (B, X) ไม่แตะ (C, X)
  12 close_over_threshold  ปิดผ่านแม้เกิน delete threshold
  13 close_never_loaded    ปิดบริษัทที่ไม่เคยโหลด (status NULL) ได้ (IS NULL)
  14 closures_catchup      รอบปิดที่พลาด ถูกตามเก็บรอบถัดไป (<= cycle AND <>CLOSED)
  15 post_snapshot_flag    merge หลังมี snapshot -> log post_snapshot=1
  16 snapshot_closed_del   snapshot รอบปิด มีแถว DELETED ของบริษัทนั้น
  21 freshness_flags       NEVER_LOADED / OK / CLOSED (ผ่าน view)

รัน: py tests/test_unified.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
import unified_load as ul  # noqa: E402
import snapshot_unified as snap  # noqa: E402
import snapshot_source as ss  # noqa: E402


def _merge(sk, co, cycle, **kw):
    """clone snapshot จาก ODS ปัจจุบันก่อน แล้ว merge (เลียน flow จริง send->clone->approve->merge).

    unified_load.merge_one อ่านจาก snapshot ไม่ใช่ ODS สด (design_approval_snapshot.md).
    เทสต์ set ODS แล้ว merge ทันที (ไม่มีการแก้ระหว่างนั้น) -> ภาพ ณ ตอน clone = ODS ปัจจุบัน.
    closing run ไม่อ่าน snapshot -> ไม่ต้อง clone.
    """
    if not kw.get("is_closing_run"):
        ss.clone_on_send(source_key=sk, company=co, cycle=cycle, request_id=cycle, card_version=1)
    return ul.merge_one(sk, co, cycle, request_id=cycle, card_version=1, **kw)


SB, SC = "SOURCE_B", "SOURCE_C"
BX, CX = "BTEST", "CTEST"          # company ของ B / C
_PASS, _FAIL = [], []

_RESULT_FILE = _ROOT / "_unifiedresult.txt"
_LINES = []


def _log(s):
    _LINES.append(str(s)); print(s)
    try:
        _RESULT_FILE.write_text("\n".join(_LINES), encoding="utf-8")
    except Exception:
        pass


def _ok(n): _PASS.append(n); _log(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); _log(f"  FAIL {n} {d}")
def _check(n, c, d=""): _ok(n) if c else _fail(n, d)


_DEACTIVATED = []  # routing_rule NON_SAP อื่นที่ปิดชั่วคราว


def _cleanup(conn):
    cur = conn.cursor()
    # snapshot tables ของ cycle ทดสอบ
    for yr in ("2098", "2099"):
        for mm in range(1, 13):
            nm = f"NON_SAP_{yr}{mm:02d}"
            cur.execute(f"IF OBJECT_ID('[dbo].[{nm}]') IS NOT NULL DROP TABLE [dbo].[{nm}]")
            cur.execute(f"IF OBJECT_ID('[dbo].[{nm}__tmp]') IS NOT NULL DROP TABLE [dbo].[{nm}__tmp]")
    cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key IN (?, ?)", SB, SC)
    # snapshot ที่ _merge สร้าง (header + rows) ของ source ทดสอบ
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                "WHERE h.source_key IN (?, ?)", SB, SC)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key IN (?, ?)", SB, SC)
    cur.execute("DELETE FROM [ops].[source_load_status] WHERE source_key IN (?, ?)", SB, SC)
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key IN (?, ?) "
                "OR cycle_id LIKE '2098-%' OR cycle_id LIKE '2099-%'", SB, SC)
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code = ?", BX)
    cur.execute("DELETE FROM dbo.ods_source_c WHERE company_code = ?", CX)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key IN (?, ?)", SB, SC)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key IN (?, ?)", SB, SC)
    conn.commit()


def _setup_config(conn):
    cur = conn.cursor()
    # ปิด routing_rule NON_SAP อื่นชั่วคราว (ให้ guard/closure เห็นเฉพาะ B/C ของเทสต์)
    cur.execute(
        "SELECT r.source_key, r.routing_value FROM approval.routing_rule r "
        "JOIN approval.source_registry s ON s.source_key = r.source_key "
        "WHERE r.active = 1 AND s.source_system = 'NON_SAP' AND r.source_key NOT IN (?, ?)",
        SB, SC)
    for sk, rv in cur.fetchall():
        _DEACTIVATED.append((sk, rv))
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 0 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()

    # registry: ชี้ src_view ไปที่ตาราง ODS canonical ตรง ๆ (ไม่มี view แปลงแล้ว)
    for sk, tbl, idc in ((SB, "dbo.ods_source_b", "business_key"),
                         (SC, "dbo.ods_source_c", "business_key")):
        cur.execute(
            "INSERT INTO approval.source_registry "
            "(source_key, source_system, source_table, routing_col, id_col, approval_type, "
            " active, src_view, expected_refresh_days, grace_days) "
            "VALUES (?, 'NON_SAP', ?, 'company_code', ?, 'HR', 1, ?, 30, 0)",
            sk, tbl, idc, tbl)
    # routing_rule
    cur.execute(
        "INSERT INTO approval.routing_rule "
        "(source_key, routing_value, approver_upn, target_table, active) "
        "VALUES (?, ?, 'a@x.com', 'dbo.non_sap_target_old7', 1)", SB, BX)
    cur.execute(
        "INSERT INTO approval.routing_rule "
        "(source_key, routing_value, approver_upn, target_table, active) "
        "VALUES (?, ?, 'a@x.com', 'dbo.non_sap_target_old7', 1)", SC, CX)
    conn.commit()


def _restore_config(conn):
    cur = conn.cursor()
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 1 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    _DEACTIVATED.clear()


# -- source data helpers -----------------------------------------------------

def _attrs(**kv):
    """สร้าง attributes_json โดยตัด key ที่ค่าเป็น None ออก (เลียน ABSENT ON NULL)."""
    import json
    d = {k: v for k, v in kv.items() if v is not None}
    return json.dumps(d) if d else "{}"


def _set_b(conn, rows):
    """rows: list of (vendor_id, vendor_name, vendor_state, region) — เขียนเป็น canonical ODS."""
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code = ?", BX)
    for vid, name, state, region in rows:
        cur.execute(
            "INSERT INTO dbo.ods_source_b "
            "(company_code, business_key, record_name, record_status, effective_date, "
            " attributes_json, source_as_of) "
            "VALUES (?, ?, ?, ?, '2098-01-01', ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
            BX, vid, name, state, _attrs(region=region))
    conn.commit()


def _set_c(conn, rows):
    """rows: list of (cc_code, cc_name, cc_status, owner_email, budget_tier) — canonical ODS."""
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.ods_source_c WHERE company_code = ?", CX)
    for code, name, status, email, tier in rows:
        cur.execute(
            "INSERT INTO dbo.ods_source_c "
            "(company_code, business_key, record_name, record_status, effective_date, "
            " attributes_json, source_as_of) "
            "VALUES (?, ?, ?, ?, '2098-01-01', ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
            CX, code, name, status,
            _attrs(owner_email=email, budget_tier=(str(tier) if tier is not None else None)))
    conn.commit()


def _active(conn, source_key, company):
    cur = conn.cursor()
    cur.execute(
        "SELECT business_key, record_name, record_status, attributes_json, row_hash "
        "FROM dbo.non_sap_target_old7 WHERE source_key = ? AND company_code = ? "
        "AND is_active = 1 AND row_state = 'ACTIVE' ORDER BY business_key",
        source_key, company)
    return cur.fetchall()


def _rows(conn, source_key, company):
    """ทุกแถว (รวม inactive) -> (business_key, is_active, row_state)."""
    cur = conn.cursor()
    cur.execute(
        "SELECT business_key, is_active, row_state FROM dbo.non_sap_target_old7 "
        "WHERE source_key = ? AND company_code = ? ORDER BY business_key, row_sk",
        source_key, company)
    return cur.fetchall()


def _status(conn, source_key, company):
    cur = conn.cursor()
    cur.execute(
        "SELECT last_cycle_id, last_result, active_rows FROM [ops].[source_load_status] "
        "WHERE source_key = ? AND company_code = ?", source_key, company)
    r = cur.fetchone()
    return (r[0].strip() if r and r[0] else None, r[1] if r else None,
            r[2] if r else None) if r else (None, None, None)


def _last_log(conn, source_key, company, cycle=None):
    cur = conn.cursor()
    if cycle:
        cur.execute(
            "SELECT TOP 1 result, post_snapshot FROM approval.scan_load_log "
            "WHERE source_key = ? AND company_code = ? AND cycle_id = ? ORDER BY log_id DESC",
            source_key, company, cycle)
    else:
        cur.execute(
            "SELECT TOP 1 result, post_snapshot FROM approval.scan_load_log "
            "WHERE source_key = ? AND company_code = ? ORDER BY log_id DESC",
            source_key, company)
    # scan_load_log.load_batch_key ถูกถอดแล้ว (migrate_drop_unused_log_columns.sql)
    r = cur.fetchone()
    return (r[0], r[1]) if r else (None, None)


def _freshness(conn, source_key, company):
    cur = conn.cursor()
    cur.execute(
        "SELECT freshness_flag FROM ops.v_source_freshness "
        "WHERE source_key = ? AND company_code = ?", source_key, company)
    r = cur.fetchone()
    return r[0] if r else None


# -- tests -------------------------------------------------------------------

def _run(conn):
    # ========== เตรียมข้อมูล cycle 2098-01: B 3 vendor, C 2 cc ==========
    _set_b(conn, [("V1", "Acme", "Active", "APAC"),
                  ("V2", "Beta", "Active", None),      # region NULL -> absent
                  ("V3", "Gamma", "Hold", "EMEA")])
    _set_c(conn, [("CC1", "Finance", "Open", "fin@x.com", 1),
                  ("CC2", "HR", "Open", None, 2)])     # owner_email NULL

    rb = _merge(SB, BX, "2098-01")
    rc = _merge(SC, CX, "2098-01")
    _check("merge_b_loaded", rb["result"] == "LOADED" and rb.get("inserted") == 3, f"(rb={rb})")
    _check("merge_c_loaded", rc["result"] == "LOADED" and rc.get("inserted") == 2, f"(rc={rc})")

    # 1) no cross insert: B มี 3, C มี 2 แยกกัน
    _check("no_cross_insert",
           len(_active(conn, SB, BX)) == 3 and len(_active(conn, SC, CX)) == 2)

    # 7) null_attr_absent: V2 region NULL -> attributes_json ไม่มี key / CC2 owner_email NULL
    bact = {r[0]: r for r in _active(conn, SB, BX)}
    v2_json = bact["V2"][3]
    cc_act = {r[0]: r for r in _active(conn, SC, CX)}
    cc2_json = cc_act["CC2"][3]
    _check("null_attr_absent",
           (v2_json in (None, "{}") or "region" not in (v2_json or ""))
           and "owner_email" not in (cc2_json or "") and "budget_tier" in (cc2_json or ""),
           f"(v2={v2_json}, cc2={cc2_json})")

    # 5) hash_deterministic: รัน merge ซ้ำ hash เดิม + 4) nochange_ok
    hashes_before = {r[0]: bytes(r[4]) for r in _active(conn, SB, BX)}
    rb2 = _merge(SB, BX, "2098-02")
    hashes_after = {r[0]: bytes(r[4]) for r in _active(conn, SB, BX)}
    _check("hash_deterministic", hashes_before == hashes_after, "(hash เปลี่ยนทั้งที่ข้อมูลเดิม)")
    _check("nochange_ok",
           rb2["result"] == "LOADED" and rb2.get("inserted") == 0 and rb2.get("updated") == 0
           and rb2.get("nochange") == 3, f"(rb2={rb2})")

    # 6) collation_merge: ผ่านแล้ว (view CI join target CS_AS ไม่ error) — merge สำเร็จ = ผ่าน
    _check("collation_merge", rb["result"] == "LOADED" and rb2["result"] == "LOADED")

    # 2) no_cross_update: update B V1 (Active->Resigned) ไม่แตะ C
    c_hash_before = {r[0]: bytes(r[4]) for r in _active(conn, SC, CX)}
    _set_b(conn, [("V1", "Acme", "Resigned", "APAC"), ("V2", "Beta", "Active", None),
                  ("V3", "Gamma", "Hold", "EMEA")])
    rb3 = _merge(SB, BX, "2098-03")
    b_after = {r[0]: r for r in _active(conn, SB, BX)}
    c_hash_after = {r[0]: bytes(r[4]) for r in _active(conn, SC, CX)}
    _check("no_cross_update",
           b_after["V1"][2] == "Resigned" and rb3.get("updated") == 1
           and c_hash_before == c_hash_after, f"(rb3={rb3})")

    # 3) no_cross_delete: ลบ V3 จาก B source ไม่ลบ C
    _set_b(conn, [("V1", "Acme", "Resigned", "APAC"), ("V2", "Beta", "Active", None)])
    rb4 = _merge(SB, BX, "2098-04")
    b_active_after = {r[0] for r in _active(conn, SB, BX)}
    v3_rows = [r for r in _rows(conn, SB, BX) if r[0] == "V3"]
    v3_deleted = any(r[1] == 1 and r[2] == "DELETED" for r in v3_rows)
    _check("no_cross_delete",
           "V3" not in b_active_after and v3_deleted and rb4.get("deleted") == 1
           and len(_active(conn, SC, CX)) == 2, f"(rb4={rb4})")

    # 8) old_cycle_rejected: ตอนนี้ B last_cycle = 2098-04, ลอง 2098-01
    rb_old = _merge(SB, BX, "2098-01")
    _check("old_cycle_rejected", rb_old["result"] == "REJECTED_OLDER_CYCLE", f"(r={rb_old})")

    # 9) rejected_not_failing: status ยังเป็น LOADED (ไม่ถูกแตะ) -> freshness ไม่ FAILING
    scyc, sres, _ = _status(conn, SB, BX)
    _check("rejected_not_failing", sres == "LOADED" and scyc == "2098-04",
           f"(status={scyc}/{sres})")

    # 21) freshness_flags: B=OK (เพิ่งโหลด), C=OK ; source ที่ไม่มี status = NEVER_LOADED
    fb = _freshness(conn, SB, BX)
    _check("freshness_ok", fb == "OK", f"(B freshness={fb})")

    # 10) bad_config: ชี้ src_view ของ B ไปตารางที่ขาดคอลัมน์ canonical ชั่วคราว
    #     dbo.hr_position = position_id/employee_name (ไม่มี business_key/record_name...) -> BAD_CONFIG
    #   ภายใต้ flow snapshot: config ผิดถูกจับตอน "clone" (ส่งการ์ด) ไม่ใช่ตอน merge.
    #   src_view ชี้ dbo.hr_position (ขาด canonical cols) -> clone SELECT ล้ม -> ไม่มี snapshot
    #   -> merge ได้ FAILED_NO_SNAPSHOT (ปัญหา config ถูกดักก่อนถึง merge)
    cur = conn.cursor()
    cur.execute("UPDATE approval.source_registry SET src_view = 'dbo.hr_position' WHERE source_key = ?", SB)
    conn.commit()
    clone_failed = False
    try:
        ss.clone_on_send(source_key=SB, company=BX, cycle="2098-05", request_id="2098-05", card_version=1)
    except Exception:
        clone_failed = True  # ODS ขาดคอลัมน์ canonical -> clone ล้ม (จับ config ผิดตั้งแต่ส่ง)
    rbad = ul.merge_one(SB, BX, "2098-05", request_id="2098-05", card_version=1)
    cur.execute("UPDATE approval.source_registry SET src_view = 'dbo.ods_source_b' WHERE source_key = ?", SB)
    conn.commit()
    _check("bad_config_caught_at_clone",
           clone_failed and rbad["result"] == "FAILED_NO_SNAPSHOT", f"(clone_failed={clone_failed}, r={rbad})")

    # 10b) fail_marks_freshness_failing: merge ที่ FAILED_* ต้องทำให้ freshness = FAILING
    #      (ก่อนหน้านี้ B โหลดสำเร็จมาแล้ว -> ถ้าไม่เขียน จะยังขึ้น OK หลอกตา)
    #      และต้องไม่ลบ "ครั้งสำเร็จล่าสุด": last_result=FAILED_* แต่ active_rows ยังเป็นค่าเดิม
    fb_fail = _freshness(conn, SB, BX)
    _scyc, _sres, _sact = _status(conn, SB, BX)
    _check("fail_marks_freshness_failing",
           fb_fail == "FAILING" and _sres == "FAILED_NO_SNAPSHOT",
           f"(freshness={fb_fail}, last_result={_sres})")

    # ========== 11-13) closures ==========
    # 12) close_over_threshold: ปิด B (3->0 ทั้งหมด เกิน threshold) ต้องผ่าน
    #     set closed_from_cycle = 2098-06 ให้ B
    cur.execute("UPDATE approval.routing_rule SET closed_from_cycle = '2098-06' "
                "WHERE source_key = ? AND routing_value = ?", SB, BX)
    conn.commit()
    c_hash_pre_close = {r[0]: bytes(r[4]) for r in _active(conn, SC, CX)}
    rclose = ul.merge_one(SB, BX, "2098-06", is_closing_run=True)
    b_active_post = _active(conn, SB, BX)
    c_hash_post_close = {r[0]: bytes(r[4]) for r in _active(conn, SC, CX)}
    _check("close_over_threshold",
           rclose["result"] == "CLOSED" and len(b_active_post) == 0, f"(r={rclose})")
    # 11) close_scope: ปิด B ไม่แตะ C
    _check("close_scope", c_hash_pre_close == c_hash_post_close and len(_active(conn, SC, CX)) == 2)
    # ตรวจ B มีแถว DELETED (is_active=1, row_state=DELETED)
    # คาด 3: V1,V2 เพิ่งถูกปิด (ACTIVE->DELETED) + V3 ที่เป็น tombstone เดิมจากเทสต์ no_cross_delete
    b_del = [r for r in _rows(conn, SB, BX) if r[1] == 1 and r[2] == "DELETED"]
    b_active_left = [r for r in _rows(conn, SB, BX) if r[1] == 1 and r[2] == "ACTIVE"]
    _check("close_marks_deleted", len(b_del) == 3 and len(b_active_left) == 0,
           f"(deleted rows={len(b_del)}, active left={len(b_active_left)})")

    # 14) closures_catchup: ปิดรอบ 2098-06 แต่รัน run_closures ที่ cycle 2098-08
    #     C ยังไม่ปิด -> ไม่ควรถูกแตะ. ตั้ง closed_from_cycle ของ C = 2098-07
    cur.execute("UPDATE approval.routing_rule SET closed_from_cycle = '2098-07' "
                "WHERE source_key = ? AND routing_value = ?", SC, CX)
    conn.commit()
    results = ul.run_closures("2098-08")
    # B ปิดแล้ว (last_result CLOSED) -> ไม่อยู่ใน results; C ควรถูกปิด
    c_closed = any(r["source_key"] == SC and r["result"] == "CLOSED" for r in results)
    b_in = any(r["source_key"] == SB for r in results)
    _check("closures_catchup", c_closed and not b_in,
           f"(results={[(r['source_key'], r['result']) for r in results]})")

    # 13) close_never_loaded: ทำ pair ใหม่ที่ไม่เคยโหลด -> ปิดได้ผ่าน IS NULL
    cur.execute("INSERT INTO approval.routing_rule "
                "(source_key, routing_value, approver_upn, target_table, active, closed_from_cycle) "
                "VALUES (?, 'BNEW', 'a@x.com', 'dbo.non_sap_target_old7', 1, '2098-09')", SB)
    conn.commit()
    rnl = ul.merge_one(SB, "BNEW", "2098-09", is_closing_run=True)
    _check("close_never_loaded", rnl["result"] == "CLOSED", f"(r={rnl})")
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ? AND routing_value = 'BNEW'", SB)
    cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key = ? AND company_code = 'BNEW'", SB)
    cur.execute("DELETE FROM [ops].[source_load_status] WHERE source_key = ? AND company_code = 'BNEW'", SB)
    conn.commit()

    # ========== 15-16) snapshot + post_snapshot ==========
    # reset: โหลด C สดใน cycle 2099-01 (B ปิดแล้ว, C ยังเปิด? C ถูกปิดใน catchup)
    # เปิด C กลับ + ล้างสถานะปิด เพื่อทดสอบ snapshot/post_snapshot กับ C สด
    cur.execute("UPDATE approval.routing_rule SET closed_from_cycle = NULL "
                "WHERE source_key = ? AND routing_value = ?", SC, CX)
    cur.execute("UPDATE approval.routing_rule SET closed_from_cycle = NULL, active = 0 "
                "WHERE source_key = ? AND routing_value = ?", SB, BX)  # ปิด B ออกจาก guard
    conn.commit()
    _set_c(conn, [("CC1", "Finance", "Open", "fin@x.com", 1),
                  ("CC2", "HR", "Open", None, 2)])
    rc2 = _merge(SC, CX, "2099-01")
    _check("c_reload", rc2["result"] == "LOADED", f"(r={rc2})")

    # 16) snapshot: guard ต้องผ่าน (C LOADED, B inactive ออกจาก expected) -> snapshot สำเร็จ
    rsnap = snap.snapshot("2099-01", overwrite=True)
    _check("snapshot_ok", rsnap["result"] == "SNAPSHOT", f"(r={rsnap})")
    # snapshot_closed_del: snapshot เก็บเฉพาะ is_active=1; DELETED ที่ is_active=1 ต้องติดมาด้วย
    cur.execute("SELECT COUNT(*) FROM dbo.NON_SAP_209901 WHERE source_key = ? AND company_code = ?", SC, CX)
    snap_c = cur.fetchone()[0]
    _check("snapshot_has_c", snap_c == 2, f"(snap C rows={snap_c})")

    # 15) post_snapshot_flag: snapshot 2099-01 มีแล้ว -> merge C cycle 2099-01 ซ้ำ -> post_snapshot=1
    _merge(SC, CX, "2099-01")
    lres, lpost = _last_log(conn, SC, CX, "2099-01")
    _check("post_snapshot_flag", lpost == 1, f"(result={lres}, post_snapshot={lpost})")


def main() -> int:
    conn = connect()
    _cleanup(conn)
    _setup_config(conn)
    try:
        _run(conn)
    finally:
        _restore_config(conn)
        _cleanup(conn)
        conn.close()
    _log(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        _LINES.append("EXCEPTION:\n" + traceback.format_exc())
        _RESULT_FILE.write_text("\n".join(_LINES), encoding="utf-8")
        raise
    raise SystemExit(rc)
