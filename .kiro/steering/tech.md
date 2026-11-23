# Tech Stack

## ภาษาและไลบรารี (`requirements.txt`)
| ด้าน | เครื่องมือ |
|---|---|
| ภาษา | Python 3 (venv ที่ `.venv`) |
| ฐานข้อมูล | Azure SQL (`datatank_thai`) ผ่าน `pyodbc` + **ODBC Driver 18 for SQL Server** |
| Callback API | FastAPI + uvicorn (`src/callback_app.py`) |
| ส่งการ์ด | Power Automate (HTTP trigger) เรียกจาก `src/pa_client.py` |
| SharePoint | Microsoft Graph app-only (`msal` + `requests`) เป็นทางหลัก; `Office365-REST-Python-Client` เป็นทางสำรอง |
| Excel export | `openpyxl`, `pandas` |
| Config | `python-dotenv` อ่าน `.env` |
| TLS | `truststore` ใช้ OS trust store (รองรับ corporate proxy) |
| Lint | ruff (`.ruff_cache`) |
| Scheduler | Windows Task Scheduler ผ่าน wrapper `.ps1` ใน `scheduler/` |

## SQL schema
- `hr`: ข้อมูลต้นทางจากทีม HR data (view `hr.v_non_sap_<ชื่อ>` / `hr.v_sap_<รหัส>` = load ล่าสุด)
- `approval`: state, config, snapshot, log (`approval_status`, `approval_log`, `routing_rule`, `source_registry`, `approval_snapshot_*`, `scan_load_log`)
- `ops`: freshness (`source_load_status`, `v_source_freshness`)
- `dbo`: ตารางปลายทาง SCD2 (`non_sap_target`, `sap_target`) และภาพรายเดือน (`NON_SAP_<yyyyMM>`, `SAP_<yyyyMM>`)
- layout ปัจจุบันคือ **WIDE** (คอลัมน์เหมือน `hr` ตรงๆ) ส่วนแบบ 7 คอลัมน์ + `attributes_json` เป็น **legacy**

## คำสั่งที่ใช้บ่อย
macOS ใช้ `.venv/bin/python` และต้อง `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` ก่อนต่อ DB
Windows ใช้ `py`

```bash
pip install -r requirements.txt
py scripts/connect_test.py                      # ทดสอบต่อ DB
py scripts/run_sql_file.py sql/<file>.sql       # รัน SQL (รันซ้ำได้)
py tests/_run_all.py                            # regression ต่อ Azure SQL จริง
py sandbox/_verify_wide_flow.py --shape non_sap # ตรวจ flow WIDE (หรือ --shape sap)
py src/send_monthly.py --cycle YYYY-MM --dry-run
py src/scan_unified.py --cycle YYYY-MM
```

เทสต์ต่อ Azure SQL จริง ไม่ใช่ mock ตรวจ `.env` และ firewall ก่อนรัน

## Environment variables (`.env`, ห้าม commit)
ดูรายการครบที่ `.env.example`: `AZURE_SQL_*`, `CALLBACK_TOKEN`, `POWER_AUTOMATE_FLOW_URL`,
`SP_TENANT`, `SP_SITE_URL`, `SP_CLIENT_ID`, `SP_CLIENT_SECRET`, `SP_DOC_LIBRARY`, `SP_ROOT_FOLDER`,
ตัวเลือก (ตรวจจากโค้ด):

| ตัวแปร | ค่าเริ่มต้น / ผล |
|---|---|
| `AZURE_SQL_SCHEMA` | `approval` |
| `SNAPSHOT_SCHEMA` | `dbo` (schema ของ `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>`) |
| `AZURE_SQL_DRIVER` | ว่าง = เลือก Driver 18 → 17 → `SQL Server` ให้เอง |
| `AZURE_SQL_TRUST_CERT` | `yes` ข้ามการ verify cert (SQL Server ภายในองค์กร) |
| `CALLBACK_TOKEN` | ว่าง = ปฏิเสธทุก request (503) เว้นแต่ `CALLBACK_ALLOW_NO_AUTH=1` (dev เท่านั้น) |
| `CALLBACK_ALLOW_UPN_FALLBACK` | `1` = เทียบสิทธิ์ด้วย UPN แทน object id (POC เท่านั้น) |
| `SYNC_ALLOWED_DOMAINS`, `SYNC_ENTRA_LOOKUP`, `SYNC_DEFAULT_TARGET_TABLE`, `SP_APPROVER_LIST` | ตัวเลือกของ sync List → `routing_rule` |
| `SP_EXPORT_ENABLED` | `0` ปิด export Excel |
| `EXPORT_HIDE_COLUMNS` | override รายการคอลัมน์ที่ซ่อนใน Excel |
| `SCAN_DELETE_PCT` / `SCAN_DELETE_MIN` | `0.20` (สัดส่วน ไม่ใช่เปอร์เซ็นต์) / `10` เกณฑ์กันลบจำนวนมาก |
| `RETENTION_DAYS` / `RETENTION_BATCH_SIZE` | `365` (ขั้นต่ำ 30) / `5000` |
| `DRY_RUN=1` | เหมือน `--dry-run` สำหรับ `send_card`, `expire_and_resend` |

## ข้อกำหนดการเขียนโค้ด
- **ทุก query ใช้ parameter** ชื่อตาราง/คอลัมน์ที่ต่อ string ต้องผ่าน whitelist หรือ regex `[A-Za-z_][A-Za-z0-9_]*`
- **เปลี่ยนสถานะแบบ atomic**: conditional `UPDATE ... WHERE status=... AND card_version=...` แล้วตรวจ rowcount ไม่ใช้ lock
- **idempotent**: `event_id` เป็น PK ใน `approval_log`, unique index การ์ด 1 ใบต่อบริษัทต่อ cycle, cycle guard
- **Collation CS_AS** บนคอลัมน์ key (`AB01` ≠ `ab01`)
- **เวลาเป็นเวลาไทย (ICT)** เก็บเป็น naive datetime
- **ห้ามเขียนค่าข้อมูลพนักงานลง log หรือ error message** เก็บเฉพาะชื่อ exception + SQLSTATE
- **ความลับอยู่ใน `.env` เท่านั้น** ห้าม hardcode ห้ามพิมพ์ออก log
- ชื่อตาราง WIDE กำหนดที่เดียวที่ `src/wide_layout.py` (`TABLES`)
- ไฟล์ SQL migration ต้องรันซ้ำได้ (idempotent) และตั้งชื่อ `sql/migrate_<เรื่อง>.sql`
- งานที่เขียนข้อมูลมี `--dry-run` (`snapshot_unified` ใช้ `--force`/`--overwrite` แทน และไม่มี dry-run) exit code: 0 สำเร็จ, 1 มีล้ม, 2 ถูก guard บล็อก (เช่น `scan_unified` snapshot BLOCKED) หรือ error
- งานที่วนหลายบริษัทต้องไม่หยุดทั้งงานเมื่อบริษัทเดียวล้ม: `send_monthly` จับ `(Exception, SystemExit)` (เพราะ `send_card` ใช้ `SystemExit` รายงาน config ผิด) แล้วไปตัวถัดไป สรุปท้ายงาน
- `cycle` ตรวจด้วย regex `^\d{4}-(0[1-9]|1[0-2])$` ก่อนใช้เสมอ
- เวลา ICT: ใช้ `timezone(timedelta(hours=7))` (ไม่ใช้ zoneinfo) และเก็บ DB เป็น naive; ฟังก์ชันเวลาของ `approval_store.py` (`_nowict`, `cycle_cutoff`) ใช้ร่วมกัน
- docstring ของโมดูลเป็นภาษาอังกฤษ ส่วนคอมเมนต์ในโค้ดและข้อความที่แสดงผู้ใช้ส่วนใหญ่เป็นภาษาไทย เอกสารใน `docs/` เป็นภาษาไทย
- `SystemExit("ข้อความ")` ใช้รายงานความผิดพลาดของ config/อินพุต (ข้อความต้องไม่มีค่าข้อมูลพนักงานหรือความลับ)

## เมื่อแก้ลอจิก
อัปเดต `docs/system_overview.md` ให้ตรงกับโค้ด (เอกสารนี้เขียนจากโค้ดจริง) และรายละเอียดตารางใน `docs/schema_reference.md`
