"""End-to-end check of every Python-side case of the SharePoint result flow (src/callback_app.py).
Real parts: the SharePoint list ApprovalLog (items are created, updated and deleted through Graph,
exactly what Power Automate does), Azure SQL (test cards for the test source __PLTEST_SRC), the
file lock, and run_pass / expire_and_resend. Faked parts: the e-mails (captured, never sent) and
the card itself (seeded in the DB, no Power Automate call). Test items use cycle ids starting
with e2e, so nothing real is touched. The script refuses to run when the list holds other items.
Run: py sandbox/e2e_callback_cases.py
"""
from __future__ import annotations
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "tests"))
os.environ["MAIL_SENDER"] = "e2e-sender@example.com"        # mail is captured, not sent
os.environ["ADMIN_ALERT_EMAIL"] = "e2e-alert@example.com"
import approval_list  # noqa: E402
import callback_app as cb  # noqa: E402
import test_callback_endpoint as T  # noqa: E402  (reuse the seeding helpers)
from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
OWNER, ADMIN = T.TEST_APPROVER_UPN, T.TEST_ADMIN_UPN
SENT: list = []
MAIL_OK = [True]
def _fake_send(self, to, subject, body):
    SENT.append((to, subject, body))
    return MAIL_OK[0]
approval_list.ApprovalListClient.send_mail = _fake_send
CLIENT = approval_list.ApprovalListClient()
PASS, FAIL = [], []
def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {'' if cond else detail}")
def utc(sec=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
def make_item(cycle, *, action="pending", cv=1, email="", at="", event_id=None, req="R1", status=None):
    fields = {"Title": f"{req}", "event_id": event_id or str(uuid.uuid4()), "request_id": req,
              "cycle_id": cycle, "card_version": cv, "action": action}
    if at:
        fields["responded_at"] = at
    if email:
        fields["responder_email"] = email
    if status:
        fields["process_status"] = status
    r = CLIENT._requests.post(CLIENT._items_url(), headers=CLIENT._h, json={"fields": fields}, timeout=30)
    r.raise_for_status()
    return r.json()["id"], fields["event_id"]
def items(cycle):
    return [r for r in CLIENT.read_rows() if r["cycle_id"] == cycle]
def run(**kw):
    SENT.clear()
    return cb.run_pass(**kw)
def mails_to(addr):
    return [s for t, s, _ in SENT if t == addr]
def clean_list():
    for r in CLIENT.read_rows():
        if r["cycle_id"].startswith("e2e"):
            CLIENT.delete_item(r["item_id"])
def clean_db(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM [approval].[approval_log] WHERE cycle_id LIKE 'e2e%'")
    cur.execute("DELETE FROM [approval].[approval_status] WHERE cycle_id LIKE 'e2e%'")
    conn.commit()
def main() -> int:
    foreign = [r for r in CLIENT.read_rows() if not r["cycle_id"].startswith("e2e")]
    if foreign:
        print(f"[ABORT] ใน list มี item จริง {len(foreign)} แถว (ไม่ใช่ e2e) ไม่รันเพื่อไม่ให้แตะข้อมูลจริง")
        return 2
    conn = connect()
    store = ApprovalStatusStore(conn, "approval.approval_status")
    clean_list()
    clean_db(conn)
    T._seed_routing(conn)
    try:
        return cases(conn, store)
    finally:
        clean_list()
        clean_db(conn)
        T._restore_routing(conn, None)
        conn.close()
def cases(conn, store) -> int:
    def st(cycle, req="R1"):
        return store.get(cycle, req)
    print("1 owner approve")
    c = "e2e_01"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at=utc(-60))
    make_item(c, action="pending")            # item ของ admin ที่ยังไม่กด
    run()
    check("approve -> APPROVED role OWNER", st(c)["status"] == "APPROVED" and st(c)["responder_role"] == "OWNER")
    check("[Recorded] ไปที่ผู้กด", any(s.startswith("[Recorded]") for s in mails_to(OWNER)), SENT)
    check("ลบ item ผู้กด + pending ของอีกคน", items(c) == [], items(c))
    print("2 admin reject (กดแทน owner)")
    c = "e2e_02"; T._seed_pending(store, c)
    make_item(c, email=ADMIN, action="reject", at=utc(-60)); make_item(c)
    run()
    check("reject -> REJECTED role ADMIN", st(c)["status"] == "REJECTED" and st(c)["responder_role"] == "ADMIN")
    check("[Recorded] ไปที่ admin", any(s.startswith("[Recorded]") for s in mails_to(ADMIN)))
    check("ลบ item ครบ", items(c) == [])
    print("3 owner และ admin กดทั้งคู่ก่อน Python มา (owner ก่อน)")
    c = "e2e_03"; T._seed_pending(store, c)
    make_item(c, email=ADMIN, action="reject", at=utc(-30))
    make_item(c, email=OWNER, action="approve", at=utc(-120))
    run()
    check("ก่อนสุด (owner) ชนะ", st(c)["status"] == "APPROVED")
    check("ผู้กดทีหลังได้ [Not Recorded] ตัดสินไปแล้ว",
          any(s.startswith("[Not Recorded]") for s in mails_to(ADMIN))
          and any("ตอบคำขอนี้ไปแล้ว" in b for t, s, b in SENT if t == ADMIN), SENT)
    check("owner ได้ [Recorded]", any(s.startswith("[Recorded]") for s in mails_to(OWNER)))
    check("ลบ item ทั้งสอง", items(c) == [])
    print("4 admin กดก่อน (เรียงตามเวลา ไม่ใช่ลำดับใน list)")
    c = "e2e_04"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at=utc(-10))
    make_item(c, email=ADMIN, action="reject", at=utc(-200))
    run()
    check("admin ชนะ -> REJECTED", st(c)["status"] == "REJECTED" and st(c)["responder_role"] == "ADMIN")
    print("5 กดหลังการ์ดหมดอายุ")
    c = "e2e_05"; T._seed_pending(store, c, expires_in_h=1)
    make_item(c, email=OWNER, action="approve", at=utc(2 * 3600))
    run()
    check("ไม่บันทึก (ยัง PENDING)", st(c)["status"] == "PENDING")
    check("[Not Recorded] เหตุผลหมดอายุ", any("หมดอายุ" in b for t, s, b in SENT if t == OWNER), SENT)
    check("ลบ item", items(c) == [])
    print("6 กดก่อนหมดอายุ แต่ Python อ่านทีหลัง")
    c = "e2e_06"; T._seed_pending(store, c, expires_in_h=1)
    make_item(c, email=OWNER, action="approve", at=utc(-1800))
    run()
    check("นับเป็นการกดที่ถูกต้อง", st(c)["status"] == "APPROVED")
    print("7 ผู้กดไม่มีสิทธิ์")
    c = "e2e_07"; T._seed_pending(store, c)
    make_item(c, email="stranger@example.com", action="approve", at=utc(-60))
    run()
    check("ไม่บันทึก", st(c)["status"] == "PENDING")
    check("[Not Recorded] เหตุผลไม่มีสิทธิ์", any("ไม่มีสิทธิ์" in b for t, s, b in SENT if t == "stranger@example.com"), SENT)
    check("ลบ item", items(c) == [])
    print("8 กดการ์ดใบเก่าหลัง resend + ลบ item ใบเก่าตอน resend")
    c = "e2e_08"; T._seed_pending(store, c, cv=1); T._seed_pending(store, c, cv=2)
    make_item(c, cv=1, action="pending"); make_item(c, cv=1, action="pending")
    make_item(c, cv=2, action="pending"); make_item(c, cv=2, action="pending")
    n = CLIENT.purge(cycle_id=c, request_id="R1", below_version=2)
    check("purge ลบเฉพาะ v1", n == 2 and sorted(r["card_version"] for r in items(c)) == [2, 2], items(c))
    make_item(c, cv=1, email=OWNER, action="approve", at=utc(-60))
    run()
    check("ใบเก่า -> ไม่บันทึก + [Not Recorded] ใบถูกแทนที่",
          st(c)["status"] == "PENDING" and any("ถูกแทนที่" in b for t, s, b in SENT if t == OWNER), SENT)
    check("item v2 ที่ pending ไม่ถูกแตะ", len([r for r in items(c) if r["card_version"] == 2]) == 2)
    print("9 event เดียวกันซ้ำ (item ถูกสร้างอีกครั้งหลังบันทึกไปแล้ว เช่น PA retry)")
    c = "e2e_09"; T._seed_pending(store, c)
    eid = str(uuid.uuid4())
    make_item(c, email=OWNER, action="approve", at=utc(-60), event_id=eid)
    run()
    make_item(c, email=OWNER, action="approve", at=utc(-30), event_id=eid)
    run()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM [approval].[approval_log] WHERE event_id = ?", eid)
    check("approval_log มี 1 แถว สถานะ APPROVED", cur.fetchone()[0] == 1 and st(c)["status"] == "APPROVED")
    check("ลบ item ที่ซ้ำ", items(c) == [])
    print("10 no_response / error / pending")
    c = "e2e_10"
    make_item(c, action="no_response"); make_item(c, action="error"); make_item(c, action="pending")
    run()
    left = items(c)
    check("no_response และ error ถูกลบ pending อยู่", [r["action"] for r in left] == ["pending"], left)
    check("error แจ้งผู้ดูแล", any(t == "e2e-alert@example.com" and "Alert" in s for t, s, _ in SENT), SENT)
    print("11 ข้อมูลไม่ครบ (ไม่มี responded_at)")
    c = "e2e_11"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at="")
    run()
    check("ไม่บันทึก + [Not Recorded] ข้อมูลไม่ถูกต้อง + แจ้งผู้ดูแล",
          st(c)["status"] == "PENDING" and any("ไม่ถูกต้อง" in b for t, s, b in SENT if t == OWNER)
          and any(t == "e2e-alert@example.com" for t, s, b in SENT), SENT)
    check("ลบ item", items(c) == [])
    print("12 ส่งอีเมลไม่สำเร็จ -> item ค้างเป็น recorded แล้วรอบหน้าส่งต่อ")
    c = "e2e_12"; T._seed_pending(store, c)
    iid, eid = make_item(c, email=OWNER, action="approve", at=utc(-60))
    MAIL_OK[0] = False
    run()
    MAIL_OK[0] = True
    left = items(c)
    check("บันทึก DB แล้ว item ค้างเป็น recorded", st(c)["status"] == "APPROVED"
          and len(left) == 1 and left[0]["process_status"] == "recorded", left)
    run()
    cur.execute("SELECT COUNT(*) FROM [approval].[approval_log] WHERE event_id = ?", eid)
    check("รอบถัดไปส่ง [Recorded] และลบ โดยไม่บันทึกซ้ำ",
          items(c) == [] and any(s.startswith("[Recorded]") for s in mails_to(OWNER)) and cur.fetchone()[0] == 1, SENT)
    print("13 DB ล้ม -> failed ไม่ลบ แล้วรอบหน้าลองใหม่สำเร็จ")
    c = "e2e_13"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at=utc(-60))
    orig = cb.process_decision
    def boom(*a, **k):
        raise cb.DecisionProcessingError("OperationalError")
    cb.process_decision = boom
    try:
        rc = run()
    finally:
        cb.process_decision = orig
    left = items(c)
    check("exit 1, item เป็น failed, ไม่ส่งอีเมล", rc == 1 and len(left) == 1 and left[0]["process_status"] == "failed"
          and not SENT, (rc, left, SENT))
    run()
    check("รอบถัดไปบันทึกสำเร็จและลบ", st(c)["status"] == "APPROVED" and items(c) == [])
    print("14 ปิดรอบ: ลบ item ที่ค้างทั้งหมดของรอบ")
    c = "e2e_14"; T._seed_pending(store, c)
    make_item(c); make_item(c, action="pending", cv=2)
    make_item(c, email=OWNER, action="approve", at=utc(-60), status="failed")
    make_item("e2e_14b", action="pending")          # รอบอื่นต้องไม่ถูกลบ
    orig = cb.process_decision
    cb.process_decision = boom
    try:
        run(close_cycle=c)
    finally:
        cb.process_decision = orig
    check("item ของรอบ e2e_14 ถูกลบหมด", items(c) == [], items(c))
    check("รอบอื่นไม่ถูกแตะ", len(items("e2e_14b")) == 1)
    check("แจ้งผู้ดูแลว่ามีผลกดที่บันทึกไม่ได้", any(t == "e2e-alert@example.com" and "Alert" in s for t, s, _ in SENT), SENT)
    print("15 รอบปกติไม่แตะ pending")
    c = "e2e_15"
    make_item(c); run()
    check("pending ยังอยู่", len(items(c)) == 1)
    print("16 dry-run ไม่เปลี่ยนอะไร")
    c = "e2e_16"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at=utc(-60))
    run(dry_run=True)
    check("DB/list/อีเมลไม่เปลี่ยน", st(c)["status"] == "PENDING" and len(items(c)) == 1 and not SENT)
    print("17 expire_and_resend อ่านผลก่อน ไม่ทำให้คำตอบที่กดก่อนหมดอายุหาย")
    c, c2 = "e2e_17", "e2e_17b"
    for cyc in (c, c2):
        T._seed_pending(store, cyc, expires_in_h=1)
        cur.execute("UPDATE [approval].[approval_status] SET expires_at = DATEADD(MINUTE, -5, "
                    "DATEADD(HOUR, 7, SYSUTCDATETIME())) WHERE cycle_id = ?", cyc)
    conn.commit()
    make_item(c, email=OWNER, action="approve", at=utc(-1800))      # กดเมื่อ 30 นาทีก่อน (ก่อนหน้าหมดอายุ)
    run()                                                          # = pre-pass ของ expire job
    import expire_and_resend as ex
    plan = ex.expire_and_resend(plan_only=True, source_key=T._SRC)
    planned = {d["cycle_id"] for d in plan["planned_detail"]}
    check("การ์ดที่อ่านผลแล้วเป็น APPROVED และไม่ถูกวางแผน EXPIRE",
          st(c)["status"] == "APPROVED" and c not in planned, (st(c)["status"], planned))
    check("การ์ดที่ไม่มีคำตอบ (e2e_17b) ถูกวางแผน EXPIRE ตามปกติ", c2 in planned, planned)
    print("18 อีเมลต่าง domain/ตัวพิมพ์ต่าง (ผู้อนุมัติต่าง tenant)")
    c = "e2e_18"; T._seed_pending(store, c)
    make_item(c, email="Admin@EXAMPLE.com", action="approve", at=utc(-60))
    run()
    check("เทียบอีเมลไม่สนตัวพิมพ์ -> ADMIN", st(c)["responder_role"] == "ADMIN")
    print("19 มีอีกรอบทำงานอยู่ (lock) -> ข้ามรอบ")
    c = "e2e_19"; T._seed_pending(store, c)
    make_item(c, email=OWNER, action="approve", at=utc(-60))
    with cb.pass_lock(0) as got:
        rc = run()
    check("ไม่ประมวลผลระหว่างมี lock", got and rc == 0 and st(c)["status"] == "PENDING" and len(items(c)) == 1)
    run()
    check("พอ lock ปล่อยแล้วประมวลผลได้", st(c)["status"] == "APPROVED")
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 0 if not FAIL else 1
if __name__ == "__main__":
    raise SystemExit(main())
