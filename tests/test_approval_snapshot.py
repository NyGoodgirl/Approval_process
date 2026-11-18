"""ทดสอบ snapshot ตอนส่งการ์ด (design_approval_snapshot.md §11) กับ DB จริง.

หลักการ: "ผู้อนุมัติเห็นชุดไหน ตอน Approve ต้อง merge ชุดนั้นเป๊ะ".
clone ถ่ายภาพเต็มของ (source, company) ณ เวลาส่ง -> merge อ่านจาก snapshot (ไม่ใช่ ODS สด).

ใช้ SOURCE_B (dbo.ods_source_b) เป็น source test, company BSNAP, cycle 2097-NN (future,
กันชนข้อมูลจริง). seed registry/routing ชั่วคราว, ปิด routing_rule NON_SAP อื่นระหว่างเทสต์
(ให้ guard deterministic), cleanup ท้ายสุด.

เคส (map จาก design §11):
  1  clone_full          clone -> ภาพมีครบทุกแถวของ (source, company) ณ เวลานั้น
  2  core_vp             ส่ง v1 -> แก้ ODS -> merge -> target ได้ชุด v1 (หัวใจ requirement)
  3  ods_add_ignored     ODS เพิ่มแถวหลังส่ง -> merge ไม่ insert แถวนั้น
  4  ods_del_kept        ODS ลบแถวหลังส่ง -> merge ไม่มาร์ค DELETED (ยังอยู่ใน snapshot)
  5  delete_detect       แถวไม่อยู่ใน snapshot ตั้งแต่ตอนส่ง -> DELETED (ภาพเต็ม)
  6  reappear            snapshot มี key ที่ target DELETED -> กลับมา ACTIVE
  7  resend_v2           resend v1->v2: 2 ภาพแยก, merge หยิบ v2 (version ที่ APPROVED)
  8  empty_skipped       snapshot ว่าง (header row_count=0) -> SKIPPED_EMPTY_SOURCE
  9  no_snapshot_fail    ไม่มี header -> FAILED_NO_SNAPSHOT (ไม่ fallback ODS)
  10 incomplete_fail     rows != header.row_count -> FAILED_SNAPSHOT_INCOMPLETE
  11 idempotent_clone    clone ซ้ำ version เดิม -> ALREADY_EXISTS, header ไม่เพิ่ม
  12 normalize_trim      ODS มี trailing space -> snapshot เก็บค่า trim -> ไม่ UPDATE ปลอม

รัน: py tests/test_approval_snapshot.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
import snapshot_source as ss  # noqa: E402
import unified_load as ul  # noqa: E402

SB = "SOURCE_B"
CO = "BSNAP"
_PASS, _FAIL = [], []

_RESULT_FILE = _ROOT / "_snapshot_result.txt"
_LINES = []
_DEACTIVATED = []


def _log(s):
    _LINES.append(str(s)); print(s)
    try:
        _RESULT_FILE.write_text("\n".join(_LINES), encoding="utf-8")
    except Exception:
        pass


def _ok(n): _PASS.append(n); _log(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); _log(f"  FAIL {n} {d}")
def _check(n, c, d=""): _ok(n) if c else _fail(n, d)


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                "WHERE h.source_key=? AND h.company_code=?", SB, CO)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE FROM approval.approval_status WHERE request_id LIKE 'SNAPT-%'")
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE FROM ops.source_load_status WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=?", CO)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key=? AND routing_value=?", SB, CO)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key=?", SB)
    conn.commit()


def _setup(conn):
    cur = conn.cursor()
    # ปิด routing_rule NON_SAP อื่นชั่วคราว (ไม่รวม SB)
    cur.execute(
        "SELECT r.source_key, r.routing_value FROM approval.routing_rule r "
        "JOIN approval.source_registry s ON s.source_key = r.source_key "
        "WHERE r.active = 1 AND s.source_system = 'NON_SAP' AND r.source_key <> ?", SB)
    for sk, rv in cur.fetchall():
        _DEACTIVATED.append((sk, rv))
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 0 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    cur.execute(
        "INSERT INTO approval.source_registry "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, "
        " active, src_view, expected_refresh_days, grace_days) "
        "VALUES (?, 'NON_SAP', 'dbo.ods_source_b', 'company_code', 'business_key', 'HR', 1, "
        " 'dbo.ods_source_b', 30, 0)", SB)
    cur.execute(
        "INSERT INTO approval.routing_rule "
        "(source_key, routing_value, approver_upn, target_table, active) "
        "VALUES (?, ?, 'a@x.com', 'dbo.non_sap_target_old7', 1)", SB, CO)
    conn.commit()


def _restore(conn):
    cur = conn.cursor()
    for sk, rv in _DEACTIVATED:
        cur.execute("UPDATE approval.routing_rule SET active = 1 "
                    "WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    _DEACTIVATED.clear()


def _set_ods(conn, rows):
    """rows: list of (business_key, record_name, record_status). เขียน ODS canonical."""
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=?", CO)
    for bk, name, status in rows:
        cur.execute(
            "INSERT INTO dbo.ods_source_b "
            "(company_code, business_key, record_name, record_status, effective_date, "
            " attributes_json, source_as_of) "
            "VALUES (?, ?, ?, ?, '2097-01-01', NULL, NULL)", CO, bk, name, status)
    conn.commit()


def _set_approved(conn, cycle, req, cv):
    cur = conn.cursor()
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id=? AND request_id=?", cycle, req)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, req, cv, SB, CO)
    conn.commit()


def _active(conn):
    cur = conn.cursor()
    cur.execute(
        "SELECT business_key, record_status FROM dbo.non_sap_target_old7 "
        "WHERE source_key=? AND company_code=? AND is_active=1 AND row_state='ACTIVE' "
        "ORDER BY business_key", SB, CO)
    return {r[0]: r[1] for r in cur.fetchall()}


def _active_all(conn):
    """รวมทั้ง ACTIVE + DELETED ที่ is_active=1 (ดู delete detection)."""
    cur = conn.cursor()
    cur.execute(
        "SELECT business_key, row_state FROM dbo.non_sap_target_old7 "
        "WHERE source_key=? AND company_code=? AND is_active=1 ORDER BY business_key", SB, CO)
    return {r[0]: r[1] for r in cur.fetchall()}


def _reset_scope(conn):
    """ล้าง target+snapshot+status ของ scope (เริ่มเคสใหม่สด)."""
    cur = conn.cursor()
    cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                "WHERE h.source_key=? AND h.company_code=?", SB, CO)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE FROM ops.source_load_status WHERE source_key=? AND company_code=?", SB, CO)
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key=? AND company_code=?", SB, CO)
    conn.commit()


def main():
    conn = connect()
    try:
        _cleanup(conn)
        _setup(conn)

        # ---- 1 clone_full ----
        cyc = "2097-01"; req = "SNAPT-01"
        _set_ods(conn, [("E01", "Alice", "Active"), ("E02", "Bob", "Active")])
        snap = ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _check("1_clone_full", snap["status"] == "CLONED" and snap["row_count"] == 2,
               f"status={snap['status']} rc={snap['row_count']}")

        # ---- 2 core_vp + 3 ods_add_ignored + 4 ods_del_kept ----
        # แก้ ODS หลังส่ง: E01->Resigned, +E99, -E02
        cur = conn.cursor()
        cur.execute("UPDATE dbo.ods_source_b SET record_status='Resigned' WHERE company_code=? AND business_key='E01'", CO)
        cur.execute("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) VALUES (?, 'E99','Charlie','Active','2097-01-05',NULL,NULL)", CO)
        cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=? AND business_key='E02'", CO)
        conn.commit()
        _set_approved(conn, cyc, req, 1)
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        tgt = _active(conn)
        _check("2_core_vp E01=Active(ไม่ใช่ Resigned)", tgt.get("E01") == "Active", str(tgt))
        _check("3_ods_add_ignored (ไม่มี E99)", "E99" not in tgt, str(tgt))
        _check("4_ods_del_kept (E02 ยังอยู่)", "E02" in tgt, str(tgt))

        # ---- 5 delete_detect: snapshot ภาพใหม่ไม่มี E02 -> E02 DELETED ----
        _reset_scope(conn)
        cyc = "2097-02"; req = "SNAPT-05a"
        _set_ods(conn, [("E01", "Alice", "Active"), ("E02", "Bob", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _set_approved(conn, cyc, req, 1)
        ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)  # โหลด E01+E02
        # รอบถัดไป: ภาพไม่มี E02 (ตัดออกตั้งแต่ตอนส่ง = ภาพเต็มของรอบใหม่)
        cyc2 = "2097-03"; req2 = "SNAPT-05b"
        _set_ods(conn, [("E01", "Alice", "Active")])  # E02 หายจาก ODS ตั้งแต่ตอนส่ง
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc2, request_id=req2, card_version=1)
        _set_approved(conn, cyc2, req2, 1)
        ul.merge_one(SB, CO, cyc2, request_id=req2, card_version=1)
        allrows = _active_all(conn)
        _check("5_delete_detect E02=DELETED", allrows.get("E02") == "DELETED", str(allrows))

        # ---- 6 reappear: E02 กลับมาในภาพ -> ACTIVE ----
        cyc3 = "2097-04"; req3 = "SNAPT-06"
        _set_ods(conn, [("E01", "Alice", "Active"), ("E02", "Bob", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc3, request_id=req3, card_version=1)
        _set_approved(conn, cyc3, req3, 1)
        ul.merge_one(SB, CO, cyc3, request_id=req3, card_version=1)
        _check("6_reappear E02=ACTIVE", _active(conn).get("E02") == "Active", str(_active(conn)))

        # ---- 7 resend_v2: 2 ภาพ, merge หยิบ v2 ----
        _reset_scope(conn)
        cyc = "2097-05"; req = "SNAPT-07"
        _set_ods(conn, [("E01", "Alice", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        cur.execute("UPDATE dbo.ods_source_b SET record_status='Transferred' WHERE company_code=? AND business_key='E01'", CO)
        conn.commit()
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=2)
        _set_approved(conn, cyc, req, 2)  # อนุมัติ v2
        ul.merge_one(SB, CO, cyc, request_id=req, card_version=2)
        _check("7_resend_v2 หยิบ v2 (Transferred)", _active(conn).get("E01") == "Transferred", str(_active(conn)))

        # ---- 8 empty_skipped ----
        _reset_scope(conn)
        cyc = "2097-06"; req = "SNAPT-08"
        _set_ods(conn, [])  # ODS ว่าง
        snap = ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _set_approved(conn, cyc, req, 1)
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        _check("8_empty_skipped (header rc=0 -> SKIPPED)",
               snap["row_count"] == 0 and r.get("result") == "SKIPPED_EMPTY_SOURCE", str(r.get("result")))

        # ---- 9 no_snapshot_fail ----
        _reset_scope(conn)
        cyc = "2097-07"; req = "SNAPT-09"
        _set_approved(conn, cyc, req, 1)  # APPROVED แต่ไม่ clone
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        _check("9_no_snapshot_fail -> FAILED_NO_SNAPSHOT", r.get("result") == "FAILED_NO_SNAPSHOT", str(r.get("result")))

        # ---- 10 incomplete_fail ----
        _reset_scope(conn)
        cyc = "2097-08"; req = "SNAPT-10"
        _set_ods(conn, [("E01", "Alice", "Active"), ("E02", "Bob", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        cur.execute("DELETE TOP (1) r FROM approval.approval_snapshot r "
                    "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                    "WHERE h.source_key=? AND h.company_code=? AND h.cycle_id=?", SB, CO, cyc)
        conn.commit()
        _set_approved(conn, cyc, req, 1)
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        _check("10_incomplete_fail -> FAILED_SNAPSHOT_INCOMPLETE",
               r.get("result") == "FAILED_SNAPSHOT_INCOMPLETE", str(r.get("result")))

        # ---- 11 idempotent_clone ----
        _reset_scope(conn)
        cyc = "2097-09"; req = "SNAPT-11"
        _set_ods(conn, [("E01", "Alice", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        snap2 = ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        cur.execute("SELECT COUNT(*) FROM approval.approval_snapshot_header "
                    "WHERE source_key=? AND company_code=? AND cycle_id=? AND card_version=1", SB, CO, cyc)
        hdr_n = cur.fetchone()[0]
        _check("11_idempotent_clone (ALREADY_EXISTS, header=1)",
               snap2["status"] == "ALREADY_EXISTS" and hdr_n == 1, f"status={snap2['status']} n={hdr_n}")

        # ---- 12 normalize_trim: ODS trailing space -> snapshot trim -> ไม่ UPDATE ปลอม ----
        _reset_scope(conn)
        cyc = "2097-10"; req = "SNAPT-12a"
        cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=?", CO)
        cur.execute("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) VALUES (?, 'E01','Alice  ','Active ','2097-01-01',NULL,NULL)", CO)
        conn.commit()
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _set_approved(conn, cyc, req, 1)
        ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        # ส่งรอบใหม่ค่าเดิมแต่ "ไม่มี space" -> hash ต้องเท่า (เพราะ snapshot trim แล้ว) -> nochange
        cyc2 = "2097-11"; req2 = "SNAPT-12b"
        cur.execute("UPDATE dbo.ods_source_b SET record_name='Alice', record_status='Active' WHERE company_code=? AND business_key='E01'", CO)
        conn.commit()
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc2, request_id=req2, card_version=1)
        _set_approved(conn, cyc2, req2, 1)
        r = ul.merge_one(SB, CO, cyc2, request_id=req2, card_version=1)
        _check("12_normalize_trim (ไม่ UPDATE ปลอม: updated=0)",
               r.get("result") == "LOADED" and r.get("updated", -1) == 0,
               f"result={r.get('result')} updated={r.get('updated')}")

        # ---- 13 attributes_json ที่มี quote + NULL ----
        _reset_scope(conn)
        cyc = "2097-12"; req = "SNAPT-13"
        cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=?", CO)
        # attributes_json มี single quote ในค่า + อีกแถว attributes_json = NULL
        cur.execute("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                    "VALUES (?, 'E01', 'Quote Co', 'Active', '2097-01-01', ?, NULL)",
                    CO, '{"note":"O\'\'Brien & co"}')
        cur.execute("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                    "VALUES (?, 'E02', 'Null Attr', 'Active', '2097-01-01', NULL, NULL)", CO)
        conn.commit()
        snap13 = ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _set_approved(conn, cyc, req, 1)
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=1)
        _check("13_attrs_quote_null (clone+merge ผ่าน, 2 rows)",
               snap13["row_count"] == 2 and r.get("result") == "LOADED" and r.get("inserted") == 2,
               f"snap_rc={snap13['row_count']} r={r.get('result')}/{r.get('inserted')}")

        # ---- 14 card_version ไม่ตรง: มีแค่ cv=1 แต่ approve cv=2 -> FAILED_NO_SNAPSHOT ----
        _reset_scope(conn)
        cyc = "2096-12"; req = "SNAPT-14"
        _set_ods(conn, [("E01", "Alice", "Active")])
        ss.clone_on_send(source_key=SB, company=CO, cycle=cyc, request_id=req, card_version=1)
        _set_approved(conn, cyc, req, 2)  # approve cv=2 แต่มีแค่ snapshot cv=1
        r = ul.merge_one(SB, CO, cyc, request_id=req, card_version=2)
        _check("14_cv_mismatch -> FAILED_NO_SNAPSHOT (ไม่หยิบ cv=1 มั่ว)",
               r.get("result") == "FAILED_NO_SNAPSHOT", str(r.get("result")))

        # ---- 15 company ที่มี single quote -> clone/merge ปลอดภัย (SQL injection guard) ----
        _reset_scope(conn)
        CO_Q = "O'B"  # company มี quote
        cyc = "2096-11"; req = "SNAPT-15"
        cur.execute("INSERT INTO approval.routing_rule (source_key, routing_value, approver_upn, target_table, active) "
                    "VALUES (?, ?, 'a@x.com', 'dbo.non_sap_target_old7', 1)", SB, CO_Q)
        cur.execute("INSERT INTO dbo.ods_source_b (company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of) "
                    "VALUES (?, 'E01', 'Quote Company', 'Active', '2096-01-01', NULL, NULL)", CO_Q)
        conn.commit()
        try:
            snap15 = ss.clone_on_send(source_key=SB, company=CO_Q, cycle=cyc, request_id=req, card_version=1)
            cur.execute("INSERT INTO approval.approval_status (cycle_id, request_id, source_system, status, card_version, source_key, routing_value, responded_at, updated_at) "
                        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), DATEADD(HOUR, 7, SYSUTCDATETIME()))", cyc, req, SB, CO_Q)
            conn.commit()
            r = ul.merge_one(SB, CO_Q, cyc, request_id=req, card_version=1)
            cur.execute("SELECT COUNT(*) FROM dbo.non_sap_target_old7 WHERE source_key=? AND company_code=? AND is_active=1", SB, CO_Q)
            cnt = cur.fetchone()[0]
            _check("15_company_quote (clone+merge ปลอดภัย)",
                   snap15["row_count"] == 1 and r.get("result") == "LOADED" and cnt == 1,
                   f"snap={snap15['row_count']} r={r.get('result')} tgt={cnt}")
        finally:
            cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key=? AND company_code=?", SB, CO_Q)
            cur.execute("DELETE r FROM approval.approval_snapshot r JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id WHERE h.source_key=? AND h.company_code=?", SB, CO_Q)
            cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key=? AND company_code=?", SB, CO_Q)
            cur.execute("DELETE FROM approval.approval_status WHERE request_id=?", req)
            cur.execute("DELETE FROM approval.scan_load_log WHERE source_key=? AND company_code=?", SB, CO_Q)
            cur.execute("DELETE FROM ops.source_load_status WHERE source_key=? AND company_code=?", SB, CO_Q)
            cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code=?", CO_Q)
            cur.execute("DELETE FROM approval.routing_rule WHERE source_key=? AND routing_value=?", SB, CO_Q)
            conn.commit()

        _log(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
        if _FAIL:
            _log("FAILED: " + ", ".join(_FAIL))
        return 1 if _FAIL else 0
    finally:
        _reset_scope(conn)
        _restore(conn)
        _cleanup(conn)
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
