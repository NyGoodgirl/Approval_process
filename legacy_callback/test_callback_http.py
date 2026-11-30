"""Test callback endpoint แบบ in-process (FastAPI TestClient) ต่อ Azure SQL จริง.

ยิง HTTP เข้า /approval/callback เหมือน Power Automate แล้วเช็กผล + สถานะใน DB.
ครอบคลุม:
  1. approve_happy    : PENDING -> callback APPROVE -> COMPLETED + status=APPROVED
  2. reject_happy     : PENDING -> callback REJECT  -> COMPLETED + status=REJECTED
  3. stale_card       : กด card_version เก่า -> REJECTED_STAMP (STALE_CARD)
  4. duplicate        : callback event เดิมซ้ำ -> DUPLICATE_IGNORED
  5. unauthorized     : responder object_id ไม่ตรง approver -> UNAUTHORIZED_RESPONDER
  6. auth_token       : ไม่มี/ผิด Bearer -> 401

รัน: py legacy_callback/test_callback_http.py
ใช้ cycle_id ขึ้นต้น cbtest และ source __CBTEST_SRC ที่เทสสร้างเอง — cleanup ท้ายสุด (ไม่พึ่ง config จริงใน DB).
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ict import iso_ict, now_ict  # noqa: E402

# บังคับ token + เปิด UPN fallback สำหรับ test ก่อน import app (app อ่าน env ตอน import)
# UPN fallback จำเป็นเพราะเทส seed approver แบบ object_id ว่าง แล้ว match ด้วย UPN
os.environ.setdefault("CALLBACK_TOKEN", "test-token")
os.environ.setdefault("CALLBACK_ALLOW_UPN_FALLBACK", "1")

from fastapi.testclient import TestClient  # noqa: E402
from _db import connect  # noqa: E402
from approval_store import ApprovalStatusStore  # noqa: E402
import callback_http_app as callback_app  # noqa: E402

client = TestClient(callback_app.app)
_AUTH = {"Authorization": f"Bearer {os.environ['CALLBACK_TOKEN']}"}
_PASS, _FAIL = [], []


def _ok(n): _PASS.append(n); print(f"  PASS {n}")
def _fail(n, d=""): _FAIL.append(n); print(f"  FAIL {n} {d}")
def _check(n, cond, d=""): _ok(n) if cond else _fail(n, d)


def _iso(dt): return iso_ict(dt)


def _cleanup(conn):
    cur = conn.cursor()
    cur.execute("DELETE FROM [approval].[approval_log] WHERE cycle_id LIKE 'cbtest%'")
    cur.execute("DELETE FROM [approval].[approval_status] WHERE cycle_id LIKE 'cbtest%'")
    conn.commit()


# เทสคาด approver = TEST_APPROVER_UPN (object_id ว่าง -> ต้องเปิด UPN fallback).
# config จริงใน DB มาจาก seed_config.py (อ่าน .env) ซึ่งอาจเป็นคนละ UPN —
# เทสจึง seed routing_rule ของตัวเองก่อนรัน แล้ว restore ค่าเดิมคืนตอนจบ
# เพื่อให้ self-contained ไม่พึ่ง config DB ที่เปลี่ยนได้.
TEST_APPROVER_UPN = "approver@example.com"


# source + rule ของเทสเอง (ไม่แตะ source จริง): สร้างก่อนรัน ลบทิ้งตอนจบ
_SRC, _CO = "__CBTEST_SRC", "1000"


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
                "approver_object_id, target_table, active) VALUES (?, ?, ?, NULL, 'dbo.x', 1)",
                _SRC, _CO, TEST_APPROVER_UPN)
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


def _payload(cycle, req="R1", cv=1, decision="APPROVE", event_id=None,
             responder_oid="", source_key="", routing_value=""):
    return {
        "decision": decision, "event_id": event_id or str(uuid.uuid4()),
        "cycle_id": cycle, "request_id": req, "card_version": cv,
        "responder_email": "approver@example.com", "responder_object_id": responder_oid,
        "comment": "ok" if decision == "APPROVE" else "no",
        "context_json": "{}", "source_key": source_key, "routing_value": routing_value,
        "approval_type": "HR",
    }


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


def _run(conn, store) -> int:
    # 1) approve happy
    c = "cbtest_c1"; _seed_pending(store, c)
    r = client.post("/approval/callback", json=_payload(c, decision="APPROVE"), headers=_AUTH)
    body = r.json()
    row = store.get(c, "R1")
    _check("approve_happy", r.status_code == 200 and body["status"] == "COMPLETED"
           and row["status"] == "APPROVED", f"({r.status_code} {body})")

    # 2) reject happy
    c = "cbtest_c2"; _seed_pending(store, c)
    r = client.post("/approval/callback", json=_payload(c, decision="REJECT"), headers=_AUTH)
    row = store.get(c, "R1")
    _check("reject_happy", r.json()["status"] == "COMPLETED" and row["status"] == "REJECTED",
           f"({r.json()})")

    # 3) stale card: ส่ง v1 แต่ล่าสุดเป็น v2
    c = "cbtest_c3"; _seed_pending(store, c, cv=1); _seed_pending(store, c, cv=2)
    stale_eid = str(uuid.uuid4())
    r = client.post("/approval/callback", json=_payload(c, cv=1, decision="APPROVE", event_id=stale_eid),
                    headers=_AUTH)
    body = r.json()
    _check("stale_card", body["status"] == "REJECTED_STAMP" and body["reason"] == "STALE_CARD",
           f"({body})")
    # a click that changed nothing is logged IGNORED with the reason, not COMPLETED
    cur = conn.cursor()
    cur.execute("SELECT processing_status, error_type FROM [approval].[approval_log] WHERE event_id = ?", stale_eid)
    log_row = cur.fetchone()
    _check("ignored_click_logged_as_IGNORED",
           log_row is not None and tuple(log_row) == ("IGNORED", "STALE_CARD"), f"({log_row})")

    # 4) duplicate: ยิง event เดิมซ้ำ 2 ครั้งบนแถวใหม่
    c = "cbtest_c4"; _seed_pending(store, c)
    eid = str(uuid.uuid4())
    r1 = client.post("/approval/callback", json=_payload(c, decision="APPROVE", event_id=eid), headers=_AUTH)
    # ยิงซ้ำ event เดิม: status ถูกเปลี่ยนเป็น APPROVED แล้ว -> mark_decision คืน NOT_PENDING
    #   -> ได้ REJECTED_STAMP(NOT_PENDING) ก่อนถึง audit duplicate. ทดสอบ idempotency ที่ audit
    #   โดย reset เป็น PENDING แล้วยิง event เดิม (จำลอง retry ที่ stamp ผ่าน)
    _seed_pending(store, c)  # reset PENDING v1 (card_version กลับเป็น 1 แต่ resend -> ยังเป็นใบล่าสุด)
    r2 = client.post("/approval/callback", json=_payload(c, decision="APPROVE", event_id=eid), headers=_AUTH)
    _check("duplicate", r2.json()["status"] == "DUPLICATE_IGNORED", f"(r1={r1.json()}, r2={r2.json()})")

    # 5) unauthorized: responder UPN ไม่ตรง approver (fallback เปิดแต่ UPN ผิด) -> ปฏิเสธ
    c = "cbtest_c5"; _seed_pending(store, c)
    bad = dict(_payload(c, decision="APPROVE"))
    bad["responder_email"] = "stranger@example.com"
    r = client.post("/approval/callback", json=bad, headers=_AUTH)
    _check("unauthorized", r.json()["status"] == "UNAUTHORIZED_RESPONDER", f"({r.json()})")

    # 6) auth token: ไม่มี Bearer -> 401
    c = "cbtest_c6"; _seed_pending(store, c)
    r = client.post("/approval/callback", json=_payload(c, decision="APPROVE"))  # ไม่มี header
    _check("auth_token", r.status_code == 401, f"({r.status_code})")

    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
