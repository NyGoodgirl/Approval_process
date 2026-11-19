"""Shared Azure SQL connection helper for POC scripts.

อ่านค่า connection จาก .env (หรือ environment variables) แล้วสร้าง pyodbc connection.
ไม่เก็บ/ไม่ print ค่า password. ใช้ร่วมกันโดย connect_test.py และ apply_schema.py.
"""

from __future__ import annotations

import os
import sys

try:
    import pyodbc
except ImportError:  # pragma: no cover - helpful message if deps missing
    print("ERROR: pyodbc not installed. Run: pip install -r requirements.txt", file=sys.stderr)
    raise

# โหลด .env ถ้ามี (ไม่บังคับ — จะใช้ environment variables ตรงๆ ก็ได้)
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


_REQUIRED = ("AZURE_SQL_SERVER", "AZURE_SQL_DATABASE", "AZURE_SQL_USER", "AZURE_SQL_PASSWORD")

# เรียงตามความชอบ: Driver 18 (แนะนำ) -> 17 -> "SQL Server" เก่าที่มากับ Windows
_PREFERRED_DRIVERS = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "SQL Server",
)


def _pick_driver() -> str:
    """เลือก ODBC driver ที่ติดตั้งบนเครื่อง (เคารพ AZURE_SQL_DRIVER ถ้าตั้งไว้)."""
    installed = set(pyodbc.drivers())
    override = os.environ.get("AZURE_SQL_DRIVER", "").strip()
    if override:
        if override not in installed:
            raise SystemExit(
                f"ไม่พบ ODBC driver '{override}' บนเครื่อง. "
                f"ที่ติดตั้งอยู่: {sorted(installed)}"
            )
        return override
    for name in _PREFERRED_DRIVERS:
        if name in installed:
            return name
    raise SystemExit(
        "ไม่พบ ODBC driver สำหรับ SQL Server บนเครื่อง. "
        "ลง 'ODBC Driver 18 for SQL Server' ก่อน (winget install Microsoft.msodbcsql.18)."
    )


def _require_env() -> dict:
    """อ่านค่าที่จำเป็นจาก env; แจ้ง error ชัดเจนถ้าขาด (ไม่ echo ค่า)."""
    missing = [name for name in _REQUIRED if not os.environ.get(name)]
    if missing:
        raise SystemExit(
            "ขาดค่า environment variable: "
            + ", ".join(missing)
            + "\nคัดลอก .env.example เป็น .env แล้วใส่ค่าจริง (ดู README ก้าว 1)."
        )
    return {
        "server": os.environ["AZURE_SQL_SERVER"],
        "database": os.environ["AZURE_SQL_DATABASE"],
        "user": os.environ["AZURE_SQL_USER"],
        "password": os.environ["AZURE_SQL_PASSWORD"],
        "driver": _pick_driver(),
    }


def connect() -> "pyodbc.Connection":
    """สร้าง connection ไป Azure SQL (เปิด encrypt ตามที่ Azure บังคับ).

    driver 18 ใช้ Encrypt=yes โดย default; driver เก่า ("SQL Server") บาง build
    ไม่รองรับคีย์ Encrypt/TrustServerCertificate เหมือนกัน จึงปรับ connection string
    ตาม driver ที่เลือก. ทั้งสองแบบยังบังคับเข้ารหัสระหว่างทางไป Azure.
    """
    cfg = _require_env()
    driver = cfg["driver"]
    base = (
        f"DRIVER={{{driver}}};"
        f"SERVER={cfg['server']},1433;"
        f"DATABASE={cfg['database']};"
        f"UID={cfg['user']};"
        f"PWD={cfg['password']};"
        "Connection Timeout=30;"
    )
    # SQL Server ภายในองค์กร (private IP) มักใช้ self-signed cert -> Driver 18 ที่
    # verify cert จะ fail (CERTIFICATE_VERIFY_FAILED). ตั้ง AZURE_SQL_TRUST_CERT=yes
    # ใน .env เพื่อข้าม verify (ยังเข้ารหัสระหว่างทาง). default=no สำหรับ Azure SQL.
    trust_cert = os.environ.get("AZURE_SQL_TRUST_CERT", "").strip().lower() in ("1", "yes", "true")
    if driver.startswith("ODBC Driver"):
        # driver 17/18: ใช้คีย์มาตรฐานใหม่
        base += f"Encrypt=yes;TrustServerCertificate={'yes' if trust_cert else 'no'};"
    else:
        # "SQL Server" เก่า: ใช้ Encrypt=yes (เข้ารหัสไป Azure) — คีย์ TrustServerCertificate
        # ไม่รองรับใน build เก่าบางตัว จึงไม่ใส่ กัน error
        base += "Encrypt=yes;"
    conn = pyodbc.connect(base)
    # pyodbc ใช้ connection pool: connection ที่เคยถูกตั้ง SNAPSHOT (clone_on_send, snapshot รายเดือน)
    # แล้วปิด จะถูกส่งต่อให้ connect() ครั้งถัดไปทั้งที่ยังเป็น SNAPSHOT (reset ของ pool ไม่คืนค่านี้)
    # ผลคืออ่านเห็นข้อมูล ณ ตอนเริ่ม transaction เช่น mark_decision ได้ STALE_CARD กับการ์ดที่ถูกต้อง
    # จึงตั้ง READ COMMITTED (ค่าเริ่มต้นของ DB ที่เปิด RCSI) ทุกครั้ง; ผู้ที่ต้องการ SNAPSHOT ตั้งเองหลังจากนี้
    conn.autocommit = True
    conn.cursor().execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    conn.autocommit = False
    return conn
