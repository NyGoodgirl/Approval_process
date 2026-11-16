"""ลิสต์ schema ทั้งหมดใน DB ปัจจุบัน (รวม schema ที่ยังไม่มีตาราง). อ่าน .env เดียวกับสคริปต์อื่น."""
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
        SELECT s.name AS schema_name,
               COUNT(o.object_id) AS object_count
        FROM sys.schemas s
        LEFT JOIN sys.objects o
               ON o.schema_id = s.schema_id AND o.type IN ('U','V')
        WHERE s.name NOT IN ('sys','INFORMATION_SCHEMA','guest',
                             'db_owner','db_accessadmin','db_securityadmin',
                             'db_ddladmin','db_backupoperator','db_datareader',
                             'db_datawriter','db_denydatareader','db_denydatawriter')
        GROUP BY s.name
        ORDER BY s.name
        """
    )
    print("schemas (ตัด system role schema ออก):")
    for name, cnt in cur.fetchall():
        print(f"  {name}  -- {cnt} object")

    print("\nตารางใต้ schema [approval]:")
    cur.execute(
        """
        SELECT o.name FROM sys.objects o
        JOIN sys.schemas s ON o.schema_id = s.schema_id
        WHERE s.name = 'approval' AND o.type IN ('U','V')
        ORDER BY o.name
        """
    )
    rows = cur.fetchall()
    if rows:
        for (n,) in rows:
            print(f"  approval.{n}")
    else:
        print("  (ไม่มีตาราง)")
