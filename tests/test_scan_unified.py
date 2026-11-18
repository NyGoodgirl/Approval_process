"""ทดสอบ scan_unified.py — วันที่ 1 scan APPROVED → merge ทุก source เข้า non_sap_target → snapshot.

ครอบ:
  1 scan_merges_both      APPROVED 2 source (B/C) -> merge เข้า non_sap_target ทั้งคู่
  2 marks_loaded          status.load_status = LOADED + target load_batch_key = cycle:source:company
  3 no_cross              B ไม่แตะ C (กันปน source_key)
  4 dup_card_blocked      insert การ์ดซ้ำ (cycle+source+company) -> ถูก unique index ปฏิเสธ
                          (เดิมเคยทดสอบ SUPERSEDED แต่ unique index กันการ์ดซ้ำที่ต้นทางแล้ว
                           SUPERSEDED จึงเป็น safety net ที่ไม่ trigger ในทางปกติ)
  5 idempotent            rerun scan รอบเดิม -> ไม่ merge ซ้ำ (ข้ามเพราะ LOADED แล้ว)
  6 bad_config            APPROVED ของ source ที่ src_view ชี้ตารางไม่มีจริง -> FAILED (ไม่ crash)
  7 snapshot_made         merge สำเร็จ -> snapshot NON_SAP_<cycle> ถูกสร้าง
  8 snapshot_skip_on_fail ถ้ามี fail -> ไม่ทำ snapshot (SNAPSHOT_SKIPPED_DUE_TO_FAILURE)

ใช้ source DEMO_B/DEMO_C (มี view) + source ปลอม NOVIEW_X (ไม่มี view) + company ZB/ZC/ZX
cycle 2096-NN. seed registry/routing/raw + APPROVED ใน approval_status. cleanup ท้ายสุด.
รัน: py tests/test_scan_unified.py
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import now_ict_naive  # noqa: E402

from _db import connect  # noqa: E402
import scan_unified as su  # noqa: E402
import snapshot_unified as snap  # noqa: E402
import snapshot_source as ss  # noqa: E402

SB, SC, SX = "DEMO_B", "DEMO_C", "NOVIEW_X"
ZB, ZC, ZX = "ZB", "ZC", "ZX"
_PASS, _FAIL = [], []
_RESULT = _ROOT / "_scanunified_result.txt"
_L = []


def _log(s):
    _L.append(str(s)); print(s); _RESULT.write_text("\n".join(_L), encoding="utf-8")


def _check(n, c, d=""):
    (_PASS if c else _FAIL).append(n)
    _log(f"  {'PASS' if c else 'FAIL'} {n} {d if not c else ''}")


_DEACT = []


def _cleanup(conn):
    cur = conn.cursor()
    for mm in range(1, 13):
        nm = f"NON_SAP_2096{mm:02d}"
        cur.execute(f"IF OBJECT_ID('[dbo].[{nm}]') IS NOT NULL DROP TABLE [dbo].[{nm}]")
        cur.execute(f"IF OBJECT_ID('[dbo].[{nm}__tmp]') IS NOT NULL DROP TABLE [dbo].[{nm}__tmp]")
    cur.execute("DELETE FROM dbo.non_sap_target_old7 WHERE source_key IN (?, ?, ?)", SB, SC, SX)
    # snapshot ที่ _approve สร้าง (header + rows) ของ source ทดสอบ
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                "WHERE h.source_key IN (?, ?, ?)", SB, SC, SX)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key IN (?, ?, ?)", SB, SC, SX)
    cur.execute("DELETE FROM [ops].[source_load_status] WHERE source_key IN (?, ?, ?)", SB, SC, SX)
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key IN (?, ?, ?) OR cycle_id LIKE '2096-%'", SB, SC, SX)
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id LIKE '2096-%' "
                "OR request_id LIKE 'zzsu-%'")
    cur.execute("DELETE FROM dbo.ods_source_b WHERE company_code = ?", ZB)
    cur.execute("DELETE FROM dbo.ods_source_c WHERE company_code = ?", ZC)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key IN (?, ?, ?)", SB, SC, SX)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key IN (?, ?, ?)", SB, SC, SX)
    conn.commit()


def _setup(conn):
    cur = conn.cursor()
    # ปิด routing_rule NON_SAP อื่นชั่วคราว (ให้ closures/snapshot guard เห็นเฉพาะของเทสต์)
    cur.execute(
        "SELECT r.source_key, r.routing_value FROM approval.routing_rule r "
        "JOIN approval.source_registry s ON s.source_key = r.source_key "
        "WHERE r.active = 1 AND s.source_system = 'NON_SAP' AND r.source_key NOT IN (?, ?, ?)",
        SB, SC, SX)
    for sk, rv in cur.fetchall():
        _DEACT.append((sk, rv))
    for sk, rv in _DEACT:
        cur.execute("UPDATE approval.routing_rule SET active = 0 WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()

    # registry: B/C ชี้ตาราง ODS canonical, X ชี้ตารางที่ไม่มี (ทดสอบ BAD_CONFIG)
    for sk, view, idc in ((SB, "dbo.ods_source_b", "business_key"),
                          (SC, "dbo.ods_source_c", "business_key"),
                          (SX, "dbo.does_not_exist", "business_key")):
        cur.execute(
            "INSERT INTO approval.source_registry "
            "(source_key, source_system, source_table, routing_col, id_col, approval_type, active, "
            " src_view, expected_refresh_days, grace_days) "
            "VALUES (?, 'NON_SAP', 'dbo.x', 'company_code', ?, 'HR', 1, ?, 30, 0)", sk, idc, view)
    for sk, rv in ((SB, ZB), (SC, ZC), (SX, ZX)):
        cur.execute("INSERT INTO approval.routing_rule "
                    "(source_key, routing_value, approver_upn, target_table, active) "
                    "VALUES (?, ?, 'a@x', 'dbo.non_sap_target_old7', 1)", sk, rv)
    # source data (canonical ODS)
    for bk, name, status, region in (("V1", "Acme", "Active", "APAC"), ("V2", "Beta", "Active", None)):
        attrs = '{"region":"%s"}' % region if region else "{}"
        cur.execute("INSERT INTO dbo.ods_source_b "
                    "(company_code, business_key, record_name, record_status, effective_date, "
                    " attributes_json, source_as_of) "
                    "VALUES (?, ?, ?, ?, '2096-01-01', ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))", ZB, bk, name, status, attrs)
    for bk, name, status, email in (("CC1", "Fin", "Open", "f@x"), ("CC2", "HR", "Open", None)):
        attrs = '{"owner_email":"%s"}' % email if email else "{}"
        cur.execute("INSERT INTO dbo.ods_source_c "
                    "(company_code, business_key, record_name, record_status, effective_date, "
                    " attributes_json, source_as_of) "
                    "VALUES (?, ?, ?, ?, '2096-01-01', ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))", ZC, bk, name, status, attrs)
    conn.commit()


def _restore(conn):
    cur = conn.cursor()
    for sk, rv in _DEACT:
        cur.execute("UPDATE approval.routing_rule SET active = 1 WHERE source_key = ? AND routing_value = ?", sk, rv)
    conn.commit()
    _DEACT.clear()


def _approve(conn, cycle, req, source_key, company, responded_offset_min=0):
    """seed แถว APPROVED ใน approval_status + clone snapshot (เลียน flow จริง send->clone->approve).

    merge (unified_load) อ่านจาก snapshot ตอนส่งการ์ด ไม่ใช่ ODS สด (design_approval_snapshot.md)
    จึงต้อง clone ก่อน approve ให้เหมือนตอน send_card ทำ. SX (ไม่มี src_view จริง) clone ไม่ได้
    -> ข้าม clone (ปล่อยให้ merge ได้ BAD_CONFIG ตาม contract check เดิม).
    """
    cur = conn.cursor()
    resp = now_ict_naive() - timedelta(days=1) \
        + timedelta(minutes=responded_offset_min)
    cur.execute(
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, source_key, routing_value, "
        " responded_at, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'APPROVED', 1, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        cycle, req, source_key, company, resp)
    conn.commit()
    # clone snapshot (เลียน send_card) — ข้าม source ที่ src_view ชี้ตารางไม่มีจริง
    try:
        ss.clone_on_send(source_key=source_key, company=company, cycle=cycle,
                         request_id=req, card_version=1)
    except Exception:
        pass  # SX (dbo.does_not_exist) clone ไม่ได้ -> merge จะได้ BAD_CONFIG/NO_SNAPSHOT


def _load_status(conn, cycle, req):
    cur = conn.cursor()
    cur.execute("SELECT load_status FROM approval.approval_status "
                "WHERE cycle_id = ? AND request_id = ?", cycle, req)
    r = cur.fetchone()
    return r[0] if r else None


def _target_batch_keys(conn, source_key, company):
    """batch key ที่ใช้จริงอยู่ใน non_sap_target (approval_status.load_batch_key ถูกถอดแล้ว)."""
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT load_batch_key FROM dbo.non_sap_target_old7 "
                "WHERE source_key = ? AND company_code = ? AND is_active = 1", source_key, company)
    return {r[0] for r in cur.fetchall()}


def _active(conn, source_key, company):
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM dbo.non_sap_target_old7 WHERE source_key = ? AND company_code = ? "
                "AND is_active = 1 AND row_state = 'ACTIVE'", source_key, company)
    return cur.fetchone()[0]


def _run(conn):
    CY = "2096-01"
    # APPROVED: B/ZB, C/ZC, X/ZX (X ไม่มี view -> FAILED)
    _approve(conn, CY, "zzsu-b", SB, ZB)
    _approve(conn, CY, "zzsu-c", SC, ZC)
    _approve(conn, CY, "zzsu-x", SX, ZX)

    # invariant ใหม่: การ์ดซ้ำ (cycle+source+company) insert ไม่ได้ — unique index กันที่ต้นทาง
    # (เดิมเทสนี้ insert ใบที่ 2 เพื่อดู SUPERSEDED; ตอนนี้พิสูจน์ว่า index ปฏิเสธการ insert ซ้ำแทน)
    dup_blocked = False
    try:
        _approve(conn, CY, "zzsu-b-old", SB, ZB, responded_offset_min=-60)
    except Exception as exc:  # pyodbc.IntegrityError (unique index violation 2601)
        dup_blocked = "UX_status_one_card_per_company" in str(exc) or "duplicate key" in str(exc).lower()
        conn.rollback()
    _check("dup_card_blocked", dup_blocked,
           "insert การ์ดซ้ำ company ควรถูก unique index ปฏิเสธ")

    r = su.scan_unified(CY)

    # 1) merge ทั้ง B และ C
    _check("scan_merges_both", _active(conn, SB, ZB) == 2 and _active(conn, SC, ZC) == 2,
           f"(B={_active(conn, SB, ZB)}, C={_active(conn, SC, ZC)})")

    # 2) mark LOADED + batch key ตรง
    lsb = _load_status(conn, CY, "zzsu-b")
    bkb = _target_batch_keys(conn, SB, ZB)
    _check("marks_loaded", lsb == "LOADED" and bkb == {f"{CY}:{SB}:{ZB}"},
           f"(status={lsb}, target batch={bkb})")

    # 3) no cross: B/C แยกกัน (รวม active = 4, ไม่มีปน)
    _check("no_cross", _active(conn, SB, ZB) == 2 and _active(conn, SC, ZC) == 2
           and _active(conn, SB, ZC) == 0 and _active(conn, SC, ZB) == 0)

    # 6) bad_config: X (src_view ชี้ตารางไม่มีจริง) -> clone ตอน send ล้ม = ไม่มี snapshot
    #    merge จึงได้ FAILED_NO_SNAPSHOT (ภายใต้ flow snapshot: ปัญหา config ถูกจับตอน clone
    #    ไม่ใช่ตอน merge). status = FAILED ตาม mapping เดิม.
    lsx = _load_status(conn, CY, "zzsu-x")
    x_result = next((m["result"] for m in r["merged"] if m["source_key"] == SX), None)
    _check("bad_config", lsx == "FAILED" and x_result == "FAILED_NO_SNAPSHOT",
           f"(status={lsx}, merge={x_result})")

    # 8) snapshot skip เพราะมี X fail
    snap_res = (r.get("snapshot") or {}).get("result")
    _check("snapshot_skip_on_fail", snap_res == "SNAPSHOT_SKIPPED_DUE_TO_FAILURE",
           f"(snapshot={snap_res})")

    # 5) idempotent: rerun -> B/C ไม่ merge ซ้ำ (ยัง active=2 เท่าเดิม, ไม่มีเวอร์ชันใหม่)
    #    เอา X ออกจากขอบเขต (ลบ APPROVED + ปิด routing_rule) เพื่อให้รอบ 2 ไม่ fail
    #    และ snapshot guard เหลือเช็กแค่ B/C -> จะได้ทดสอบ snapshot_made ด้วย
    cur = conn.cursor()
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id = ? AND request_id = 'zzsu-x'", CY)
    cur.execute("UPDATE approval.routing_rule SET active = 0 WHERE source_key = ? AND routing_value = ?", SX, ZX)
    conn.commit()
    r2 = su.scan_unified(CY)
    _check("idempotent",
           _active(conn, SB, ZB) == 2 and _active(conn, SC, ZC) == 2 and r2["scanned"] == 0,
           f"(scanned rerun={r2['scanned']}, B={_active(conn, SB, ZB)})")

    # 7) snapshot_made: รอบ 2 ไม่มี fail แล้ว -> snapshot ถูกสร้าง
    #    (r2 scanned=0 แต่ closures/snapshot ยังรัน) ตรวจตารางจริง
    made = snap._table_exists(conn.cursor(), "dbo", "NON_SAP_209601")
    _check("snapshot_made", made, f"(snapshot exists={made})")


def main():
    conn = connect()
    _cleanup(conn)
    _setup(conn)
    try:
        _run(conn)
    finally:
        _restore(conn)
        _cleanup(conn)
        conn.close()
    _log(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        _L.append("EXCEPTION:\n" + traceback.format_exc())
        _RESULT.write_text("\n".join(_L), encoding="utf-8")
        raise
