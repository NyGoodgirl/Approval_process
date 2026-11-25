"""Verify: guard ใหม่ใน register_send/resubmit กัน 'อนุมัติหายเงียบ' (bug #2).

จำลอง race ตรง ๆ: สร้าง row PENDING cv=1 แล้วเรียก register_send ด้วย
expected_card_version ที่ "ไม่ตรง" กับ row ปัจจุบัน (จำลองว่ามี decision เปลี่ยน
version ไปแล้วในช่วง mark -> send) ต้องได้ RaceLostError และ row เดิมต้องไม่ถูก
เขียนทับ.

ตรงข้าม: expected ตรง -> ต้อง UPDATE สำเร็จ (resend ปกติยังทำงาน).

ทุกอย่างใช้ cycle ขึ้นต้น __guardtest + ลบท้ายสุด.
รัน: .venv/bin/python sandbox/_verify_resend_guard.py
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
from _ict import iso_ict, now_ict  # noqa: E402
from approval_store import ApprovalStatusStore, RaceLostError  # noqa: E402

_TABLE = "approval.approval_status"
CY, RQ = "zzguardtest", "GUARD:1"


def _iso(dt):
    return iso_ict(dt)


def main() -> None:
    conn = connect()
    store = ApprovalStatusStore(conn, _TABLE)
    now = now_ict()
    passed, failed = [], []

    def ok(n): passed.append(n); print(f"  PASS {n}")
    def bad(n, d=""): failed.append(n); print(f"  FAIL {n} {d}")

    try:
        # cleanup ก่อน
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {_TABLE} WHERE cycle_id = ?", CY)
        conn.commit()

        # 1) ส่งครั้งแรก -> INSERT PENDING cv=1 (expected=None, ไม่ guard)
        store.register_send(
            cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="EV-1",
            card_version=1, notified_at=_iso(now),
            expires_at=_iso(now + timedelta(hours=24)), record_count=1,
            target_table="dbo.x", source_key="GUARD", routing_value="1",
            waiting="owner@example.com")
        row = store.get(CY, RQ)
        if row and row["status"] == "PENDING" and int(row["card_version"]) == 1:
            ok("first_send_insert")
        else:
            bad("first_send_insert", str(row))

        # 2) จำลอง 'decision เปลี่ยน version' : set เป็น APPROVED cv=1 ตรง ๆ
        #    (ในระบบจริง mark_decision ทำ ไม่เปลี่ยน version แต่ decision/resend อื่น
        #     อาจทำ row ไม่อยู่ที่ version ที่ caller คาด — เราจำลองด้วย expected ผิด)
        cur.execute(
            f"UPDATE {_TABLE} SET status='APPROVED', responded_by='owner@example.com', "
            f"responded_at=DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE cycle_id=? AND request_id=?", CY, RQ)
        conn.commit()

        # 3) resend โดย caller คิดว่า row ยัง cv=1 "PENDING" -> ส่ง expected=99 (ไม่ตรง)
        #    guard ต้องกัน: RaceLostError + row เดิม (APPROVED) ไม่ถูกแตะ
        raised = False
        try:
            store.register_send(
                cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="EV-2",
                card_version=2, notified_at=_iso(now),
                expires_at=_iso(now + timedelta(hours=24)), record_count=1,
                target_table="dbo.x", source_key="GUARD", routing_value="1",
                waiting="owner@example.com", expected_card_version=99)
        except RaceLostError:
            raised = True
        after = store.get(CY, RQ)
        if raised and after["status"] == "APPROVED" and after["responded_by"] == "owner@example.com":
            ok("guard_blocks_overwrite")  # อนุมัติไม่หาย
        else:
            bad("guard_blocks_overwrite", f"raised={raised} status={after['status']} by={after['responded_by']}")

        # 4) resend ที่ expected ตรง (cv=1) -> ต้องสำเร็จ (resend ปกติยังทำงาน)
        #    reset เป็น PENDING cv=1 ก่อน
        cur.execute(
            f"UPDATE {_TABLE} SET status='PENDING', responded_by=NULL, "
            f"responded_at=NULL, card_version=1 WHERE cycle_id=? AND request_id=?", CY, RQ)
        conn.commit()
        store.register_send(
            cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="EV-3",
            card_version=2, notified_at=_iso(now),
            expires_at=_iso(now + timedelta(hours=24)), record_count=1,
            target_table="dbo.x", source_key="GUARD", routing_value="1",
            waiting="owner@example.com", expected_card_version=1)
        row2 = store.get(CY, RQ)
        if row2["status"] == "PENDING" and int(row2["card_version"]) == 2 and row2["event_id"] == "EV-3":
            ok("guard_allows_valid_resend")
        else:
            bad("guard_allows_valid_resend", str(row2))

    finally:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {_TABLE} WHERE cycle_id = ?", CY)
        conn.commit()
        conn.close()

    print(f"\n{len(passed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
