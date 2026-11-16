"""Smoke test ยืนยันว่า schema guard ทำงานจริงบน Azure SQL.

พิสูจน์ว่า constraint ที่ออกแบบไว้บล็อก/อนุญาตค่าได้ถูกต้อง:
  1. trailing-space guard: insert source_key = 'A ' -> ต้องโดนปฏิเสธ
  2. collation CS: 'AB01' กับ 'ab01' เป็นคนละ key (insert 2 แถวได้)
  3. status CHECK: insert status แปลก ๆ -> ต้องโดนปฏิเสธ
  4. source_system CHECK: ค่านอก NON_SAP/SAP -> ต้องโดนปฏิเสธ

รัน: py tests/smoke_schema.py
เขียน/ลบข้อมูลทดสอบในตารางจริง (cleanup ท้ายสุด) — ใช้ key ที่ขึ้นต้น __smoke
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

_SCHEMA = "approval"
_REG = f"[{_SCHEMA}].[source_registry]"
_PASS, _FAIL = [], []


def _ok(name: str) -> None:
    _PASS.append(name)
    print(f"  PASS {name}")


def _bad(name: str, detail: str = "") -> None:
    _FAIL.append(name)
    print(f"  FAIL {name} {detail}")


def _insert_reg(cur, source_key, source_system="SAP", routing_col="c", id_col="id"):
    cur.execute(
        f"INSERT INTO {_REG} (source_key, source_system, source_table, routing_col, id_col) "
        "VALUES (?, ?, ?, ?, ?)",
        source_key, source_system, "dbo.t", routing_col, id_col,
    )


def _cleanup(conn) -> None:
    cur = conn.cursor()
    cur.execute(f"DELETE FROM {_REG} WHERE source_key LIKE '__smoke%'")
    conn.commit()


def main() -> int:
    conn = connect()
    _cleanup(conn)  # กันค้างจากรอบก่อน

    # 1) trailing-space guard: 'A ' (มี space ท้าย) ต้องโดนปฏิเสธ
    try:
        cur = conn.cursor()
        _insert_reg(cur, "__smoke_A ")  # trailing space
        conn.commit()
        _bad("trailing_space_rejected", "(insert ค่าที่มี space ท้ายผ่านได้ = guard ไม่ทำงาน)")
    except Exception:
        conn.rollback()
        _ok("trailing_space_rejected")

    # 2) collation CS: 'AB01' กับ 'ab01' เป็นคนละ key -> insert ได้ทั้งคู่
    try:
        cur = conn.cursor()
        _insert_reg(cur, "__smoke_AB01")
        _insert_reg(cur, "__smoke_ab01")
        conn.commit()
        _ok("collation_case_sensitive")
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        _bad("collation_case_sensitive", f"({type(e).__name__})")

    # 3) status CHECK (ใช้ตาราง status) — ค่าสถานะแปลกต้องโดนปฏิเสธ
    try:
        cur = conn.cursor()
        cur.execute(
            f"INSERT INTO [{_SCHEMA}].[approval_status] "
            "(cycle_id, request_id, source_system, status, card_version) "
            "VALUES (?, ?, ?, ?, ?)",
            "__smoke_c", "__smoke_r", "SAP", "BOGUS_STATUS", 1,
        )
        conn.commit()
        _bad("status_check_rejected", "(insert status แปลกผ่านได้)")
    except Exception:
        conn.rollback()
        _ok("status_check_rejected")

    # 4) source_system CHECK — ค่านอก NON_SAP/SAP ต้องโดนปฏิเสธ
    try:
        cur = conn.cursor()
        _insert_reg(cur, "__smoke_badss", source_system="XXX")
        conn.commit()
        _bad("source_system_check_rejected", "(insert source_system แปลกผ่านได้)")
    except Exception:
        conn.rollback()
        _ok("source_system_check_rejected")

    _cleanup(conn)
    conn.close()

    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
