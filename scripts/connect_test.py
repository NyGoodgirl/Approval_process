"""ทดสอบว่า Python ต่อ Azure SQL ได้ (ก้าว 3 ใน README).

รัน: py scripts/connect_test.py
สำเร็จ -> พิมพ์ 'Connected OK' + เวอร์ชัน SQL Server + รายการ schema ที่มี.
"""

from __future__ import annotations

import sys
from pathlib import Path

# ให้ import _db ได้ไม่ว่าจะรันจากที่ไหน
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402


def main() -> int:
    try:
        with connect() as conn:
            cur = conn.cursor()
            cur.execute("SELECT @@VERSION;")
            version = cur.fetchone()[0]
            cur.execute("SELECT DB_NAME();")
            db_name = cur.fetchone()[0]
        print("Connected OK")
        print(f"  database: {db_name}")
        print(f"  version : {version.splitlines()[0]}")
        return 0
    except Exception as error:  # noqa: BLE001 - POC: report class + short message
        print(f"Connection FAILED: {type(error).__name__}", file=sys.stderr)
        print(f"  {str(error).splitlines()[0]}", file=sys.stderr)
        print(
            "\nเช็ก: (1) firewall เปิดให้ IP เครื่องแล้วหรือยัง "
            "(2) ค่าใน .env ถูกไหม (3) ลง ODBC Driver 18 แล้วหรือยัง",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
