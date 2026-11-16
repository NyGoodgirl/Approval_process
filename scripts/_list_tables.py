"""ลิสต์ตาราง/วิว ใน DB ปัจจุบัน (ตรวจสถานะ setup). อ่าน .env เดียวกับสคริปต์อื่น."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

with connect() as conn:
    cur = conn.cursor()
    cur.execute("SELECT DB_NAME()")
    print("DB:", cur.fetchone()[0])
    cur.execute(
        """
        SELECT s.name AS sch, o.name AS obj, o.type_desc
        FROM sys.objects o JOIN sys.schemas s ON o.schema_id = s.schema_id
        WHERE o.type IN ('U','V') AND s.name IN ('approval','dbo','ops')
        ORDER BY s.name, o.name
        """
    )
    for sch, obj, td in cur.fetchall():
        print(f"  {sch}.{obj}  ({td})")
