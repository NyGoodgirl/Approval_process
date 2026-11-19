"""พอร์ต test state-machine ของ ApprovalStatusStore มารันกับ Azure SQL จริง.

เทียบกับ test_status_store.py เดิม (ที่รันด้วย FakeSpark) — ชุดนี้รันกับ DB จริง
เพื่อพิสูจน์ว่า logic เดิมยังเป๊ะหลังเปลี่ยน persistence เป็น pyodbc/T-SQL.

ครอบคลุม:
  1. latest_card_guard   : กดการ์ดเวอร์ชันเก่า -> STALE_CARD
  2. expiry_guard        : กดหลังหมดอายุ -> EXPIRED
  3. scan_strict_cutoff  : list_loadable ใช้ `<` (ไม่เอาที่ตรง cutoff)
  4. midnight_tie        : responded_at == cutoff -> ไม่ถูกโหลด
  7. resubmit            : REJECTED -> resubmit -> PENDING v+1
  8. race_double_decision: mark_decision ซ้ำ -> ครั้งที่สอง NOT_PENDING (atomic)
  9. trailing_space_norm : key มี space ท้าย -> TRIM ให้เท่ากับ key ปกติ

รัน: py tests/test_store_azuresql.py
ใช้ cycle_id ขึ้นต้น __test — cleanup ท้ายสุด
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

_TABLE = "approval.approval_status"
_PASS, _FAIL = [], []


def _iso(dt: datetime) -> str:
    return iso_ict(dt)


def _ok(name):
    _PASS.append(name); print(f"  PASS {name}")


def _fail(name, detail=""):
    _FAIL.append(name); print(f"  FAIL {name} {detail}")


def _check(name, cond, detail=""):
    _ok(name) if cond else _fail(name, detail)


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM [approval].[approval_status] WHERE cycle_id LIKE 'zztest%'")
    conn.commit()


def _send(store, cycle, req="R1", cv=1, expires_in_h=24, record_count=5):
    now = now_ict()
    # resend (แถวมีอยู่แล้ว) ต้องบอกสถานะเดิม; ส่งครั้งแรกไม่ต้อง
    cur_row = store.get(cycle, req)
    store.register_send(
        expected_card_version=int(cur_row["card_version"]) if cur_row else None,
        expected_status=cur_row["status"] if cur_row else None,
        cycle_id=cycle, request_id=req, source_system="SAP", event_id=f"evt-{cv}",
        card_version=cv, notified_at=_iso(now),
        expires_at=_iso(now + timedelta(hours=expires_in_h)),
        record_count=record_count, target_table="dbo.tgt",
        source_key="SRC", routing_value="1000",
    )
    return now


def main() -> int:
    conn = connect()
    store = ApprovalStatusStore(conn, _TABLE)
    _cleanup(conn)

    # 1) latest-card guard
    c = "zztest_c1"; _send(store, c, cv=1)
    _send(store, c, cv=2)  # resend -> v2 ล่าสุด
    r = store.mark_decision(cycle_id=c, request_id="R1", card_version=1,
                            decision="APPROVE", responded_by="u@x",
                            responded_at=_iso(now_ict()))
    _check("latest_card_guard", r == "STALE_CARD", f"(got {r})")

    # 2) expiry guard
    c = "zztest_c2"; now = _send(store, c, cv=1, expires_in_h=1)
    late = now + timedelta(hours=2)
    r = store.mark_decision(cycle_id=c, request_id="R1", card_version=1,
                            decision="APPROVE", responded_by="u@x", responded_at=_iso(late))
    _check("expiry_guard", r == "EXPIRED", f"(got {r})")

    # 3) scan strict cutoff + 4) midnight tie
    c = "zztest_c3"; now = _send(store, c, cv=1)
    resp = now + timedelta(hours=1)
    store.mark_decision(cycle_id=c, request_id="R1", card_version=1, decision="APPROVE",
                        responded_by="u@x", responded_at=_iso(resp))
    # อ่าน responded_at จริงจาก DB (ถูกปัดเป็น DATETIME2(3) = ms) มาใช้เป็น cutoff
    # เพื่อทดสอบ "tie จริง" ที่ precision เดียวกัน (ไม่ใช่ค่า microsec ที่ส่งเข้าไป)
    # driver คืน DATETIME2 เป็น str -> parse เป็น datetime ก่อน
    stored_raw = store.get(c, "R1")["responded_at"]
    stored = (stored_raw if isinstance(stored_raw, datetime)
              else datetime.fromisoformat(str(stored_raw)))
    before = store.list_loadable(stored + timedelta(seconds=1))  # ห่างชัดเจน -> ควรเจอ
    tie = store.list_loadable(stored)  # cutoff == responded_at -> strict < จึงไม่เอา
    got_before = any(x["cycle_id"] == c for x in before)
    got_tie = any(x["cycle_id"] == c for x in tie)
    _check("scan_strict_cutoff", got_before, "(ควรเจอเมื่อ cutoff > responded)")
    _check("midnight_tie", not got_tie, "(ไม่ควรเจอเมื่อ cutoff == responded)")

    # 7) resubmit จาก REJECTED
    c = "zztest_c7"; now = _send(store, c, cv=1)
    store.mark_decision(cycle_id=c, request_id="R1", card_version=1, decision="REJECT",
                        responded_by="u@x", responded_at=_iso(now + timedelta(hours=1)))
    rs = store.resubmit(cycle_id=c, request_id="R1", source_system="SAP", event_id="evt-rs",
                        notified_at=_iso(now_ict()),
                        expires_at=_iso(now_ict() + timedelta(hours=24)),
                        record_count=5, target_table="dbo.tgt")
    cur_row = store.get(c, "R1")
    _check("resubmit", rs["resubmitted"] and cur_row["status"] == "PENDING"
           and int(cur_row["card_version"]) == 2, f"(got {rs}, status={cur_row['status']})")

    # 8) race double decision -> ครั้งสอง NOT_PENDING
    c = "zztest_c8"; now = _send(store, c, cv=1)
    r1 = store.mark_decision(cycle_id=c, request_id="R1", card_version=1, decision="APPROVE",
                             responded_by="u@x", responded_at=_iso(now + timedelta(hours=1)))
    r2 = store.mark_decision(cycle_id=c, request_id="R1", card_version=1, decision="APPROVE",
                             responded_by="u@x", responded_at=_iso(now + timedelta(hours=1)))
    _check("race_double_decision", r1 == "APPLIED" and r2 == "NOT_PENDING", f"(got {r1}, {r2})")

    # 9) trailing-space normalize: key มี space ท้าย -> TRIM -> หาเจอแถวเดิม
    c = "zztest_c9"; _send(store, c, cv=1)
    row_padded = store.get(c + "  ", "R1  ")  # ส่ง key ที่มี space -> store ควร TRIM
    _check("trailing_space_norm", row_padded is not None and row_padded["cycle_id"] == c,
           "(TRIM key แล้วควรเจอแถวเดิม)")

    _cleanup(conn)
    conn.close()
    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
