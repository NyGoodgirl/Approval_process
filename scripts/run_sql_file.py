"""รันไฟล์ .sql ลง DB (แยก batch ด้วย GO) — ใช้ตอน setup DB ใหม่โดยไม่มี DBeaver.

รัน: py scripts/run_sql_file.py sql/seed_source_hr.sql
idempotent ขึ้นกับตัวไฟล์ SQL เอง (ไฟล์ setup ของโปรเจคเขียน IF NOT EXISTS ไว้แล้ว).
ใช้ connection helper เดียวกับสคริปต์อื่น (อ่าน .env).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402


def _split_batches(sql_text: str) -> list:
    batches: list = []
    current: list = []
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
    if len(sys.argv) < 2:
        print("usage: py scripts/run_sql_file.py <path-to.sql>", file=sys.stderr)
        return 2
    sql_path = Path(sys.argv[1])
    if not sql_path.is_absolute():
        sql_path = Path(__file__).resolve().parent.parent / sql_path
    if not sql_path.exists():
        print(f"ไม่พบไฟล์: {sql_path}", file=sys.stderr)
        return 1

    batches = _split_batches(sql_path.read_text(encoding="utf-8"))
    print(f"อ่าน {len(batches)} batch จาก {sql_path.name}")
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
        print(f"รันสำเร็จ ({len(batches)} batch)")
        return 0
    except Exception as error:  # noqa: BLE001
        print(f"ล้มเหลว: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
