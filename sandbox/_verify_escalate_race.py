"""Verify: escalate race — owner approve ที่ version N (ไม่ bump version) ต้องไม่ถูก
register_send เขียนทับกลับเป็น PENDING (finding #11).

จำลอง:
  1. INSERT PENDING cv=1
  2. mark_escalated (row ยัง PENDING cv=1, escalated_at set)
  3. owner approve -> mark_decision -> APPROVED cv=1 (version ไม่เปลี่ยน)
  4. escalate เรียก register_send(expected_card_version=1, expected_status='PENDING')
     -> guard เจอ status=APPROVED (ไม่ตรง PENDING) -> RaceLostError, APPROVED ไม่หาย

ตรงข้าม (control): ถ้า row ยัง PENDING จริง register_send(expected PENDING,1) ต้องสำเร็จ.

cycle ขึ้นต้น zzescrace + ลบท้ายสุด.
รัน: .venv/bin/python sandbox/_verify_escalate_race.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore, RaceLostError  # noqa: E402

_TABLE = "approval.approval_status"
_ICT = timezone(timedelta(hours=7))
CY, RQ = "zzescrace", "ESC:1"


def _iso(dt):
    return dt.astimezone(_ICT).isoformat()


def main() -> None:
    conn = connect()
    store = ApprovalStatusStore(conn, _TABLE)
    now = datetime.now(_ICT)
    passed, failed = [], []

    def ok(n): passed.append(n); print(f"  PASS {n}")
    def bad(n, d=""): failed.append(n); print(f"  FAIL {n} {d}")

    try:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {_TABLE} WHERE cycle_id = ?", CY); conn.commit()

        # 1) first send -> PENDING cv=1
        store.register_send(
            cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="E1",
            card_version=1, notified_at=_iso(now),
            expires_at=_iso(now + timedelta(hours=24)), record_count=1,
            target_table="dbo.x", source_key="ESC", routing_value="1",
            waiting="owner@x.com")

        # 2) escalate marks row (ยัง PENDING cv=1)
        assert store.mark_escalated(cycle_id=CY, request_id=RQ, card_version=1)

        # 3) owner approve ที่ cv=1 -> APPROVED, version ไม่เปลี่ยน
        res = store.mark_decision(
            cycle_id=CY, request_id=RQ, card_version=1, decision="APPROVE",
            responded_by="owner@x.com", responded_at=_iso(now), responder_role="OWNER")
        row = store.get(CY, RQ)
        if res == "APPLIED" and row["status"] == "APPROVED" and int(row["card_version"]) == 1:
            ok("owner_approved_at_v1")
        else:
            bad("owner_approved_at_v1", f"{res} {row['status']} cv={row['card_version']}")

        # 4) escalate เรียก register_send(expected cv=1, status=PENDING)
        #    row เป็น APPROVED cv=1 แล้ว -> guard (status=PENDING) ไม่ match -> RaceLostError
        raised = False
        try:
            store.register_send(
                cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="E2",
                card_version=2, notified_at=_iso(now),
                expires_at=_iso(now + timedelta(hours=24)), record_count=1,
                target_table="dbo.x", source_key="ESC", routing_value="1",
                waiting="owner@x.com", keep_escalation=True,
                expected_card_version=1, expected_status="PENDING")
        except RaceLostError:
            raised = True
        after = store.get(CY, RQ)
        # หัวใจ: APPROVAL ต้องไม่หาย
        if raised and after["status"] == "APPROVED" and after["responded_by"] == "owner@x.com":
            ok("approval_preserved_on_escalate_race")
        else:
            bad("approval_preserved_on_escalate_race",
                f"raised={raised} status={after['status']} by={after['responded_by']}")

        # 5) control: row PENDING จริง -> register_send(expected PENDING,1) สำเร็จ
        cur.execute(
            f"UPDATE {_TABLE} SET status='PENDING', responded_by=NULL, responded_at=NULL, "
            f"card_version=1 WHERE cycle_id=? AND request_id=?", CY, RQ)
        conn.commit()
        store.register_send(
            cycle_id=CY, request_id=RQ, source_system="NON_SAP", event_id="E3",
            card_version=2, notified_at=_iso(now),
            expires_at=_iso(now + timedelta(hours=24)), record_count=1,
            target_table="dbo.x", source_key="ESC", routing_value="1",
            waiting="owner@x.com", keep_escalation=True,
            expected_card_version=1, expected_status="PENDING")
        r2 = store.get(CY, RQ)
        if r2["status"] == "PENDING" and int(r2["card_version"]) == 2 and r2["event_id"] == "E3":
            ok("valid_escalate_resend_still_works")
        else:
            bad("valid_escalate_resend_still_works", str(r2))

    finally:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {_TABLE} WHERE cycle_id = ?", CY); conn.commit()
        conn.close()

    print(f"\n{len(passed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
