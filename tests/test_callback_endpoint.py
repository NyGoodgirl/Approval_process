"""Test การรับผลอนุมัติผ่าน SharePoint list (src/callback_app.py) ต่อ Azure SQL จริง.
ไม่ใช้ Graph: ป้อนแถวจำลองและ FakeIO (แทน SharePoint + อีเมล) เข้า process_rows แล้วเช็กสถานะใน DB,
อีเมลที่ส่ง, item ที่ถูกลบ/ตั้งสถานะ.
ครอบคลุม: approve/reject → recorded + [Recorded] + ลบ item · cross_tenant (เทียบอีเมล) ·
unauthorized/stale/expired → [Not Recorded] + เหตุผล · duplicate · invalid · first_click_wins ·
recorded แล้วเหลือแค่ส่งอีเมล+ลบ · อีเมลล้ม item ค้าง · DB ล้ม → failed ไม่ลบ ·
error/no_response เก็บกวาด · pending ไม่ถูกแตะ · เรียงตาม responded_at · previous_cycle
รัน: py tests/test_callback_endpoint.py
ใช้ cycle_id ขึ้นต้น pltest และ source __PLTEST_SRC ที่เทสสร้างเอง — cleanup ท้ายสุด.
"""
from __future__ import annotations

import sys
import uuid
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _ict import iso_ict, now_ict  # noqa: E402

from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
import callback_app as pr  # noqa: E402
_PASS, _FAIL = [], []


def _ok(n): _PASS.append(n); print(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); print(f"  FAIL {n} {d}")
def _check(n, cond, d=""): _ok(n) if cond else _fail(n, d)


def _iso(dt): return iso_ict(dt)


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM [approval].[approval_log] WHERE cycle_id LIKE 'pltest%'")
    cur.execute("DELETE FROM [approval].[approval_status] WHERE cycle_id LIKE 'pltest%'")
    conn.commit()


# เทสคาด approver = TEST_APPROVER_UPN (config มี object_id แต่ทางใหม่เทียบอีเมลอย่างเดียว).
# config จริงใน DB มาจาก seed_config.py (อ่าน .env) ซึ่งอาจเป็นคนละ UPN —
# เทสจึง seed routing_rule ของตัวเองก่อนรัน แล้ว restore ค่าเดิมคืนตอนจบ
# เพื่อให้ self-contained ไม่พึ่ง config DB ที่เปลี่ยนได้.
TEST_APPROVER_UPN = "approver@example.com"
TEST_ADMIN_UPN = "admin@example.com"


# source + rule ของเทสเอง (ไม่แตะ source จริง): สร้างก่อนรัน ลบทิ้งตอนจบ
_SRC, _CO = "__PLTEST_SRC", "1001"


def _drop_test_config(cur):
    cur.execute("DELETE FROM [approval].[routing_rule] WHERE source_key = ?", _SRC)
    cur.execute("DELETE FROM [approval].[source_registry] WHERE source_key = ?", _SRC)


def _seed_routing(conn):
    """สร้าง source_registry + routing_rule ของเทส (approver = TEST_APPROVER_UPN, object_id ว่าง).

    ใช้ source_key ของเทสเอง จึงไม่พึ่งและไม่แก้ rule ของ source จริงใน DB.
    """
    cur = conn.cursor()
    _drop_test_config(cur)
    cur.execute("INSERT INTO [approval].[source_registry] (source_key, source_system, source_table, "
                "routing_col, id_col, approval_type, active) "
                "VALUES (?, 'NON_SAP', 'dbo.x', 'company_code', 'id', 'HR', 1)", _SRC)
    cur.execute("INSERT INTO [approval].[routing_rule] (source_key, routing_value, approver_upn, "
                "approver_object_id, admin_upn, target_table, active) "
                "VALUES (?, ?, ?, 'oid-in-home-tenant', ?, 'dbo.x', 1)",
                _SRC, _CO, TEST_APPROVER_UPN, TEST_ADMIN_UPN)
    conn.commit()
    return None


def _restore_routing(conn, prev):
    """ลบ source + rule ของเทสทิ้ง (prev ไม่ใช้แล้ว เก็บ signature เดิมไว้)."""
    cur = conn.cursor()
    _drop_test_config(cur)
    conn.commit()


def _seed_pending(store, cycle, req="R1", cv=1, expires_in_h=24):
    now = now_ict()
    # จัดสถานการณ์: ตั้งแถวเป็น PENDING vN แม้มีแถวอยู่แล้ว (resend / reset หลังอนุมัติ) จึงบอกสถานะเดิมให้
    # register_send ชัดๆ (ไม่บอก = ส่งครั้งแรก ซึ่งจะถูกปฏิเสธเมื่อมีการ์ดอยู่แล้ว)
    cur_row = store.get(cycle, req)
    store.register_send(
        expected_card_version=int(cur_row["card_version"]) if cur_row else None,
        expected_status=cur_row["status"] if cur_row else None,
        cycle_id=cycle, request_id=req, source_system="NON_SAP", event_id=f"e-{cv}",
        card_version=cv, notified_at=_iso(now),
        expires_at=_iso(now + timedelta(hours=expires_in_h)),
        record_count=5, target_table="dbo.x",
        source_key=_SRC, routing_value=_CO,
    )


def main() -> int:
    conn = connect()
    store = ApprovalStatusStore(conn, "approval.approval_status")
    _cleanup(conn)
    _prev_routing = _seed_routing(conn)  # ตั้ง approver = TEST_APPROVER_UPN ชั่วคราว
    try:
        return _run(conn, store)
    finally:
        _restore_routing(conn, _prev_routing)  # คืน config เดิมเสมอ
        _cleanup(conn)
        conn.close()


def _utc(sec=0):
    """เวลา UTC ปัจจุบัน + sec วินาที แบบที่ SharePoint ส่งมา"""
    from datetime import datetime, timezone
    return (datetime.now(timezone.utc) + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
def _row(cycle, req="R1", cv=1, action="approve", event_id=None, email=TEST_APPROVER_UPN,
         item_id="1", responded_at=None, status="new"):
    return {"item_id": item_id, "event_id": event_id or str(uuid.uuid4()), "cycle_id": cycle,
            "request_id": req, "card_version": cv, "action": action,
            "responded_at": _utc(0) if responded_at is None else responded_at,
            "email": email.lower(), "process_status": status}
class FakeIO:
    mail_enabled = True
    def __init__(self, mail_ok=True):
        self.mail_ok, self.sent, self.deleted, self.statuses, self.purged = mail_ok, [], [], {}, []
    def set_status(self, i, s): self.statuses[i] = s
    def delete_item(self, i): self.deleted.append(i)
    def purge_other_pending(self, cycle, req, ver, excl): self.purged.append((cycle, req, ver, tuple(excl)))
    def send_mail(self, to, subject, body):
        self.sent.append((to, subject, body))
        return self.mail_ok
def _go(conn, rows, io=None):
    io = io or FakeIO()
    res = pr.process_rows(conn, rows, io)
    return io, res["counts"], res["alerts"]
def _run(conn, store) -> int:
    c = "pltest_c1"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c)])
    st = store.get(c, "R1")
    _check("approve_recorded", st["status"] == "APPROVED" and io.statuses.get("1") == "recorded"
           and io.deleted == ["1"] and n.get("RECORDED") == 1, f"({st['status']} {io.statuses} {io.deleted} {n})")
    _check("recorded_mail", len(io.sent) == 1 and io.sent[0][1].startswith("[Recorded]")
           and io.sent[0][0] == TEST_APPROVER_UPN, f"({io.sent})")
    _check("other_pending_purged", io.purged == [(c, "R1", 1, ("1",))], f"({io.purged})")
    c = "pltest_c2"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c, action="reject")])
    _check("reject_recorded", store.get(c, "R1")["status"] == "REJECTED" and io.deleted == ["1"], f"({n})")
    # config มี object_id แต่ผู้กดมาจากอีก tenant -> เทียบอีเมล ต้องผ่าน
    c = "pltest_c3"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c, email="APPROVER@Example.com")])
    _check("cross_tenant_email_match", n.get("RECORDED") == 1 and store.get(c, "R1")["responder_role"] == "OWNER", f"({n})")
    c = "pltest_c4"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c, email="stranger@example.com")])
    _check("unauthorized_not_recorded", store.get(c, "R1")["status"] == "PENDING" and io.deleted == ["1"]
           and io.sent and io.sent[0][1].startswith("[Not Recorded]") and "สิทธิ์" in io.sent[0][2], f"({io.sent})")
    c = "pltest_c5"; _seed_pending(store, c, cv=1); _seed_pending(store, c, cv=2)
    io, n, _ = _go(conn, [_row(c, cv=1)])
    _check("stale_card_not_recorded", io.sent and io.sent[0][1].startswith("[Not Recorded]")
           and io.deleted == ["1"] and not io.purged, f"({io.sent})")
    c = "pltest_c6"; _seed_pending(store, c, expires_in_h=24)
    io, n, _ = _go(conn, [_row(c, responded_at=_utc(30 * 3600))])  # กดหลังหมดอายุ
    _check("expired_click_not_recorded", store.get(c, "R1")["status"] == "PENDING"
           and io.sent and "หมดอายุ" in io.sent[0][2], f"({io.sent})")
    # กดก่อนหมดอายุ แต่ Python อ่านทีหลัง (responded_at เก่า) -> นับ
    c = "pltest_c7"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c, responded_at=_utc(-3600))])
    _check("click_before_expiry_counts", store.get(c, "R1")["status"] == "APPROVED", f"({n})")
    c = "pltest_c8"; _seed_pending(store, c)
    eid = str(uuid.uuid4())
    _go(conn, [_row(c, event_id=eid)])
    io, n, _ = _go(conn, [_row(c, event_id=eid)])  # แถวเดิมโผล่อีก (เช่นลบไม่สำเร็จ)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM [approval].[approval_log] WHERE event_id = ?", eid)
    _check("duplicate_single_audit_and_recorded_mail", cur.fetchone()[0] == 1 and n.get("RECORDED") == 1
           and io.sent[0][1].startswith("[Recorded]"), f"({n} {io.sent})")
    c = "pltest_c9"; _seed_pending(store, c)
    bad = _row(c); bad["card_version"] = None
    io, n, alerts = _go(conn, [bad])
    _check("invalid_row", store.get(c, "R1")["status"] == "PENDING" and io.deleted == ["1"] and alerts, f"({alerts})")
    # owner กดก่อน admin: ส่งมาสลับลำดับ ต้องเรียงตาม responded_at
    c = "pltest_c10"; _seed_pending(store, c)
    rows = [_row(c, email=TEST_ADMIN_UPN, action="reject", item_id="2", responded_at=_utc(-5)),
            _row(c, email=TEST_APPROVER_UPN, action="approve", item_id="1", responded_at=_utc(-60))]
    io, n, _ = _go(conn, rows)
    subj = {to: sub for to, sub, _ in io.sent}
    _check("first_click_wins", store.get(c, "R1")["status"] == "APPROVED"
           and subj.get(TEST_APPROVER_UPN, "").startswith("[Recorded]")
           and subj.get(TEST_ADMIN_UPN, "").startswith("[Not Recorded]")
           and sorted(io.deleted) == ["1", "2"], f"({subj} {io.deleted})")
    # recorded แล้ว: ไม่แตะ DB เหลือแค่ส่งอีเมล + ลบ
    c = "pltest_c11"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c, status="recorded")])
    _check("recorded_row_only_mails_and_deletes", store.get(c, "R1")["status"] == "PENDING"
           and io.deleted == ["1"] and io.sent and io.sent[0][1].startswith("[Recorded]"))
    # อีเมลล้ม: item ต้องค้าง (ไม่ลบ) รอบหน้าลองใหม่
    c = "pltest_c12"; _seed_pending(store, c)
    io, n, _ = _go(conn, [_row(c)], FakeIO(mail_ok=False))
    _check("mail_failure_keeps_item", store.get(c, "R1")["status"] == "APPROVED" and io.deleted == []
           and io.statuses.get("1") == "recorded" and n.get("MAIL_RETRY") == 1, f"({n} {io.deleted})")
    # error / no_response: เก็บกวาด, error แจ้งผู้ดูแล, pending ไม่แตะ
    c = "pltest_c13"
    rows = [_row(c, action="error", item_id="1"), _row(c, action="no_response", item_id="2"),
            _row(c, action="pending", item_id="3")]
    io, n, alerts = _go(conn, rows)
    _check("error_no_response_cleaned_pending_kept", sorted(io.deleted) == ["1", "2"] and len(alerts) == 1
           and not io.sent, f"({io.deleted} {alerts})")
    # DB error -> failed ไม่ลบ ไม่ส่งอีเมล
    orig = pr.process_decision
    def _boom(*a, **k):
        raise pr.DecisionProcessingError("OperationalError")
    pr.process_decision = _boom
    try:
        io, n, _ = _go(conn, [_row("pltest_c14")])
    finally:
        pr.process_decision = orig
    _check("db_error_failed_no_delete", io.statuses.get("1") == "failed" and io.deleted == [] and not io.sent
           and n.get("RETRY") == 1, f"({io.statuses} {n})")
    # unit: เรียงตาม responded_at, previous_cycle
    ordered = pr.click_rows([_row("x", item_id="2", responded_at="2026-11-25T08:00:05Z"),
                             _row("x", item_id="1", responded_at="2026-11-25T08:00:01Z"),
                             _row("x", action="pending", item_id="3"),
                             _row("x", item_id="4", status="recorded")])
    _check("click_rows_order", [r["item_id"] for r in ordered][:2] == ["1", "2"] and "3" not in [r["item_id"] for r in ordered])
    from datetime import datetime, timezone, timedelta as td
    ict = timezone(td(hours=7))
    _check("previous_cycle", pr.previous_cycle(datetime(2026, 12, 1, 6, 0, tzinfo=ict)) == "2026-11"
           and pr.previous_cycle(datetime(2027, 1, 1, 6, 0, tzinfo=ict)) == "2026-12")
    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1
if __name__ == "__main__":
    raise SystemExit(main())
