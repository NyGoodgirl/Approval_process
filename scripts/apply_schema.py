"""รัน sql/schema.sql ลง Azure SQL อัตโนมัติ (ก้าว 3 ใน README).

รัน: py scripts/apply_schema.py

- แยก batch ด้วย 'GO' (pyodbc ส่งทีละ batch ไม่ได้ส่ง GO ตรงๆ)
- idempotent: schema.sql เช็ค IF NOT EXISTS อยู่แล้ว รันซ้ำได้
- จบแล้วตรวจว่าได้ครบ 7 ตารางใต้ schema approval
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

_SCHEMA_FILE = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"
_EXPECTED_TABLES = {
    "approval_status",
    "approval_log",
    "source_registry",
    "routing_rule",
    "target_field_map",
    "scan_load_log",
    "routing_rule_history",
}


def _split_batches(sql_text: str) -> list[str]:
    """แยกสคริปต์ด้วยบรรทัดที่เป็น 'GO' (case-insensitive) — ข้าม batch ว่าง."""
    batches: list[str] = []
    current: list[str] = []
    for line in sql_text.splitlines():
        if line.strip().upper() == "GO":
            chunk = "\n".join(current).strip()
            if chunk:
                batches.append(chunk)
            current = []
        else:
            current.append(line)
    tail = "\n".join(current).strip()
    if tail:
        batches.append(tail)
    return batches


def main() -> int:
    if not _SCHEMA_FILE.exists():
        print(f"ไม่พบไฟล์ schema: {_SCHEMA_FILE}", file=sys.stderr)
        return 1

    sql_text = _SCHEMA_FILE.read_text(encoding="utf-8")
    batches = _split_batches(sql_text)
    print(f"อ่าน {len(batches)} batch จาก {_SCHEMA_FILE.name}")

    try:
        with connect() as conn:
            cur = conn.cursor()
            for i, batch in enumerate(batches, 1):
                try:
                    cur.execute(batch)
                    conn.commit()
                except Exception as error:  # noqa: BLE001
                    print(f"  batch {i} FAILED: {type(error).__name__}: "
                          f"{str(error).splitlines()[0]}", file=sys.stderr)
                    raise
            print(f"รัน schema สำเร็จ ({len(batches)} batch)")

            # ตรวจว่าตารางครบ
            cur.execute(
                """
                SELECT t.name
                FROM sys.tables t
                JOIN sys.schemas s ON t.schema_id = s.schema_id
                WHERE s.name = 'approval'
                """
            )
            found = {row[0] for row in cur.fetchall()}
    except Exception as error:  # noqa: BLE001
        print(f"ล้มเหลว: {type(error).__name__}", file=sys.stderr)
        return 1

    missing = _EXPECTED_TABLES - found
    print(f"\nตารางใต้ schema [approval]: {len(found)} ตาราง")
    for name in sorted(found):
        mark = "+" if name in _EXPECTED_TABLES else "?"
        print(f"  [{mark}] {name}")
    if missing:
        print(f"\n[WARN] ยังขาด: {', '.join(sorted(missing))}", file=sys.stderr)
        return 1
    print(f"\n[OK] ครบ {len(_EXPECTED_TABLES)} ตารางตามที่ต้องการ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
