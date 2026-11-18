"""ทดสอบ Flow 4 (expire_and_resend) กับ Azure SQL จริง — โหมด dry-run (ไม่ยิง PA).

พิสูจน์ "สมอง" ของงานรายวัน expire+resend:
  1. due_expired_resend : PENDING ที่หมดอายุ -> EXPIRED แล้ว resend เป็น PENDING v+1
  2. not_due_skipped    : PENDING ที่ยังไม่หมดอายุ -> ไม่แตะ (คง PENDING v เดิม)
  3. approved_untouched : APPROVED ไม่โผล่ใน list_pending -> ไม่ถูก expire/resend
  4. resend_increments  : resend ซ้ำรอบสอง -> card_version เดินต่อ (+1 เรื่อย ๆ)
  5. summary_counts     : summary นับ checked/expired/resent/skipped ถูก
  6. lapsed_no_resend   : cycle ข้ามเดือน (เลยวันที่ 1) -> EXPIRED ค้าง ไม่ resend

ใช้ dry_run=True -> send_card ไม่ยิง Power Automate แต่ยังเดิน path จริง
(config lookup + build card + register_send) ทุกขั้น. การยิง PA จริงพิสูจน์แยกตอน
รันมือ (py src/expire_and_resend.py โดยมี POWER_AUTOMATE_FLOW_URL).

seed config ชั่วคราว (source_registry + routing_rule) สำหรับ ZZT_SRC/1000 โดยตั้ง
status_col = NULL -> count_by_status คืน {} -> ไม่ต้องมี source table จริง.
cleanup ทั้ง status + config ท้ายสุด (cycle_id / source_key ขึ้นต้น zz).

รัน: py tests/test_expire_and_resend.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import iso_ict, now_ict  # noqa: E402

from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
from expire_and_resend import expire_and_resend  # noqa: E402

_TABLE = "approval.approval_status"
_SRC_KEY = "ZZT_SRC"
_ROUTING = "1000"
_TARGET = "dbo.non_sap_target_old7"
_ODS = "dbo.zz_ods_expire"  # ตาราง ODS ชั่วคราวให้ clone_on_send อ่าน
# cycle ต้องเป็น YYYY-MM จริง (send_card -> clone_on_send validate) ใช้อนาคตกันชนข้อมูลจริง
_C_DUE = "2097-01"
_C_FRESH = "2097-02"
_C_APPR = "2097-03"
_PASS, _FAIL = [], []


def _iso(dt: datetime) -> str:
    return iso_ict(dt)


def _ok(name):
    _PASS.append(name); print(f"  PASS {name}")


def _fail(name, detail=""):
    _FAIL.append(name); print(f"  FAIL {name} {detail}")


def _check(name, cond, detail=""):
    _ok(name) if cond else _fail(name, detail)


def _seed_config(conn):
    """seed ODS table + source_registry + routing_rule ชั่วคราวสำหรับ ZZT_SRC/1000.

    send_card ปัจจุบัน clone ภาพจาก ODS ก่อนส่ง เลยต้องมีตาราง ODS จริงที่ src_view ชี้ไป
    และมีคอลัมน์ canonical ครบ (business_key, record_name, record_status, ...).
    """
    cur = conn.cursor()
    # ตาราง ODS ชั่วคราว (canonical) ให้ clone_on_send อ่าน
    cur.execute(f"IF OBJECT_ID('{_ODS}') IS NOT NULL DROP TABLE {_ODS}")
    cur.execute(
        f"CREATE TABLE {_ODS} ("
        " company_code    NVARCHAR(64)  NOT NULL,"
        " business_key    NVARCHAR(128) NOT NULL,"
        " record_name     NVARCHAR(256) NULL,"
        " record_status   NVARCHAR(64)  NULL,"
        " effective_date  DATE          NULL,"
        " attributes_json NVARCHAR(MAX) NULL,"
        " source_as_of DATETIME2(3) NULL)"
    )
    cur.execute(
        f"INSERT INTO {_ODS} "
        "(company_code, business_key, record_name, record_status, effective_date, "
        " attributes_json, source_as_of) "
        "VALUES (?, 'ZZK1', 'Position A', 'ACTIVE', '2097-01-01', '{}', DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        _ROUTING,
    )
    # registry: NON_SAP + src_view ชี้ไปตาราง ODS ด้านบน
    cur.execute("DELETE FROM [approval].[routing_rule] WHERE source_key = ?", _SRC_KEY)
    cur.execute("DELETE FROM [approval].[source_registry] WHERE source_key = ?", _SRC_KEY)
    cur.execute(
        "INSERT INTO [approval].[source_registry] "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, "
        " active, src_view, status_col) "
        "VALUES (?, 'NON_SAP', ?, 'company_code', 'business_key', 'FIN', 1, ?, NULL)",
        _SRC_KEY, _ODS, _ODS,
    )
    cur.execute(
        "INSERT INTO [approval].[routing_rule] "
        "(source_key, routing_value, approver_upn, approver_object_id, target_table, active) "
        "VALUES (?, ?, 'zz-approver@example.com', NULL, ?, 1)",
        _SRC_KEY, _ROUTING, _TARGET,
    )
    conn.commit()


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM [approval].[approval_status] "
        "WHERE cycle_id LIKE 'zztest%' OR source_key = ?", _SRC_KEY)
    # snapshot (rows ก่อน header ตาม FK) ของ source ทดสอบ
    cur.execute(
        "DELETE r FROM approval.approval_snapshot r "
        "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id = r.snapshot_header_id "
        "WHERE h.source_key = ?", _SRC_KEY)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE source_key = ?", _SRC_KEY)
    cur.execute("DELETE FROM [approval].[routing_rule] WHERE source_key = ?", _SRC_KEY)
    cur.execute("DELETE FROM [approval].[source_registry] WHERE source_key = ?", _SRC_KEY)
    cur.execute(f"IF OBJECT_ID('{_ODS}') IS NOT NULL DROP TABLE {_ODS}")
    conn.commit()


def _send(store, cycle, *, cv=1, expires_in_h=24, record_count=5):
    """ลงทะเบียน PENDING ใบใหม่ (เหมือน Flow 1 ส่งการ์ด) ด้วย config ZZT_SRC/1000."""
    now = now_ict()
    store.register_send(
        cycle_id=cycle, request_id="zzr1", source_system="SAP", event_id=f"evt-{cycle}-{cv}",
        card_version=cv, notified_at=_iso(now),
        expires_at=_iso(now + timedelta(hours=expires_in_h)),
        record_count=record_count, target_table=_TARGET,
        source_key=_SRC_KEY, routing_value=_ROUTING,
    )
    return now


def main() -> int:
    conn = connect()
    store = ApprovalStatusStore(conn, _TABLE)
    _cleanup(conn)
    _seed_config(conn)

    # ---- 1) & 5) PENDING หมดอายุ -> EXPIRED + resend PENDING v2 ----
    c_due = _C_DUE
    _send(store, c_due, cv=1, expires_in_h=1, record_count=7)
    # ---- 2) PENDING ยังไม่หมดอายุ -> ต้องไม่ถูกแตะ ----
    c_fresh = _C_FRESH
    _send(store, c_fresh, cv=1, expires_in_h=48, record_count=3)
    # ---- 3) APPROVED -> ไม่อยู่ใน list_pending -> ไม่ถูก expire/resend ----
    c_appr = _C_APPR
    now_appr = _send(store, c_appr, cv=1, expires_in_h=1)
    store.mark_decision(cycle_id=c_appr, request_id="zzr1", card_version=1,
                        decision="APPROVE", responded_by="u@x",
                        responded_at=_iso(now_appr + timedelta(minutes=5)))

    # รัน Flow 4 ที่เวลา "2 ชม.ข้างหน้า" -> c_due หมดอายุแล้ว, c_fresh ยังไม่
    now_ref = now_ict() + timedelta(hours=2)
    summary = expire_and_resend(now_utc=_iso(now_ref), dry_run=True, source_key=_SRC_KEY)

    due_row = store.get(c_due, "zzr1")
    fresh_row = store.get(c_fresh, "zzr1")
    appr_row = store.get(c_appr, "zzr1")

    _check("due_expired_resend",
           due_row["status"] == "PENDING" and int(due_row["card_version"]) == 2,
           f"(status={due_row['status']}, v={due_row['card_version']})")
    _check("not_due_skipped",
           fresh_row["status"] == "PENDING" and int(fresh_row["card_version"]) == 1,
           f"(status={fresh_row['status']}, v={fresh_row['card_version']})")
    _check("approved_untouched",
           appr_row["status"] == "APPROVED" and int(appr_row["card_version"]) == 1,
           f"(status={appr_row['status']}, v={appr_row['card_version']})")

    # summary: ตรวจ 1 ใบ expired, 1 ใบ resent, อย่างน้อย 1 ใบ skipped (c_fresh)
    _check("summary_counts",
           summary["expired"] == 1 and summary["resent"] == 1
           and summary["skipped_not_due"] >= 1,
           f"(summary={summary})")

    # ---- 4) resend ซ้ำรอบสอง -> card_version เดินเป็น 3 ----
    # ตอนนี้ c_due เป็น PENDING v2 (expires = now_ref + 24h). รันอีกรอบที่เวลาเลยไปอีก
    now_ref2 = now_ref + timedelta(hours=25)
    summary2 = expire_and_resend(now_utc=_iso(now_ref2), dry_run=True, source_key=_SRC_KEY)
    due_row2 = store.get(c_due, "zzr1")
    _check("resend_increments",
           due_row2["status"] == "PENDING" and int(due_row2["card_version"]) == 3,
           f"(status={due_row2['status']}, v={due_row2['card_version']}, summary={summary2})")

    # ---- 6) cycle ข้ามเดือน -> EXPIRED ค้าง ไม่ resend ----
    # ใช้ cycle อดีต (request_id แยก) ให้ cutoff (วันที่ 1 เดือนถัดไป) ผ่านไปนานแล้ว
    # หมดอายุแล้วแน่นอน แต่เพราะเลยเส้นตัด -> ต้องไม่ resend, การ์ดค้างที่ EXPIRED v เดิม
    c_lapse = "2000-01"
    now_l = now_ict()
    store.register_send(
        cycle_id=c_lapse, request_id="zzlapse", source_system="SAP",
        event_id="evt-lapse-1", card_version=1, notified_at=_iso(now_l),
        expires_at=_iso(now_l),  # หมดอายุทันที
        record_count=2, target_table=_TARGET,
        source_key=_SRC_KEY, routing_value=_ROUTING,
    )
    summary3 = expire_and_resend(now_utc=_iso(now_l + timedelta(hours=1)),
                                 dry_run=True, source_key=_SRC_KEY)
    lapse_row = store.get(c_lapse, "zzlapse")
    _check("lapsed_no_resend",
           lapse_row["status"] == "EXPIRED" and int(lapse_row["card_version"]) == 1
           and summary3.get("lapsed", 0) >= 1,
           f"(status={lapse_row['status']}, v={lapse_row['card_version']}, "
           f"lapsed={summary3.get('lapsed')})")

    _cleanup(conn)
    conn.close()
    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
