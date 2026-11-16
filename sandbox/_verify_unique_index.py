"""Verify: unique index UX_status_one_card_per_company มีจริง + บล็อก insert ซ้ำ company.

ทดสอบด้วยการ insert 2 แถว (cycle, source, company เดียวกัน) แต่ request_id ต่างกัน
-> แถวที่สองต้องโดน unique index reject. ทำทั้งหมดใน transaction แล้ว ROLLBACK
เสมอ (ไม่ทิ้งข้อมูลทดสอบไว้).

รัน: .venv/bin/python sandbox/_verify_unique_index.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

CY, SK, CO = "2099-01", "VERIFY_SRC", "9999"


def main() -> None:
    conn = connect()
    cur = conn.cursor()

    # 1) ยืนยันว่า index มีอยู่จริง
    cur.execute(
        "SELECT i.name, i.is_unique, i.has_filter "
        "FROM sys.indexes i "
        "WHERE i.name = 'UX_status_one_card_per_company' "
        "AND i.object_id = OBJECT_ID('approval.approval_status')")
    r = cur.fetchone()
    if not r:
        print("FAIL: ไม่พบ index UX_status_one_card_per_company")
        conn.close()
        return
    print(f"index พบแล้ว: name={r[0]} is_unique={r[1]} has_filter={r[2]}")

    # 2) ทดสอบ insert 2 แถว company เดียวกัน request_id ต่างกัน
    insert = (
        "INSERT INTO approval.approval_status "
        "(cycle_id, request_id, source_system, status, card_version, "
        " source_key, routing_value, updated_at) "
        "VALUES (?, ?, 'NON_SAP', 'PENDING', 1, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))")
    blocked = False
    try:
        cur.execute(insert, CY, f"{SK}:{CO}", SK, CO)          # แถวที่ 1 (ตาม convention)
        cur.execute(insert, CY, "SOMETHING_ELSE", SK, CO)      # แถวที่ 2 (ชื่อมั่ว, company เดิม)
        print("FAIL: insert แถวที่สองผ่านได้ — index ไม่ได้บล็อก!")
    except Exception as exc:  # noqa: BLE001
        blocked = True
        first = str(exc).splitlines()[0]
        print(f"แถวที่สองถูกบล็อก (ตามที่ควร): {type(exc).__name__}")
        print(f"  -> {first}")
    finally:
        conn.rollback()  # ไม่ทิ้งข้อมูลทดสอบไว้เด็ดขาด

    # 3) ยืนยันว่า rollback แล้วไม่เหลืออะไร
    cur.execute(
        "SELECT COUNT(*) FROM approval.approval_status "
        "WHERE cycle_id=? AND source_key=?", CY, SK)
    left = cur.fetchone()[0]
    print(f"\nหลัง rollback เหลือแถวทดสอบ: {left} ({'CLEAN' if left == 0 else 'LEFTOVER!'})")
    print("ผล:", "PASS — index บังคับ 1 company 1 การ์ด/รอบ ได้จริง" if blocked and left == 0
          else "CHECK NEEDED")
    conn.close()


if __name__ == "__main__":
    main()
