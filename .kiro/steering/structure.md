# Project Structure

## โครงสร้างโฟลเดอร์
```
Approval_POC/
├─ README.md · HOW_TO_RUN.md · requirements.txt · .env.example
├─ src/          โค้ดระบบทั้งหมด (flat ไม่มี package ย่อย)
├─ sql/          DDL และ migration
├─ scripts/      เครื่องมือผู้ดูแล + helper ทดสอบ (ไฟล์ขึ้นต้น _ = helper ชั่วคราว/ตรวจสอบ)
├─ scheduler/    wrapper .ps1 + register_tasks.ps1 สำหรับ Windows Task Scheduler
├─ legacy_callback/ ทางรับผล HTTP เดิม (เก็บไว้ใช้เมื่อจำเป็น ไม่อยู่ใน flow หลัก)
├─ run/          สคริปต์ช่วยรันมือ (.ps1, บางตัว legacy)
├─ tests/        regression ต่อ Azure SQL จริง (`_run_all.py` รันทั้งชุด)
├─ sandbox/      test ladder, สคริปต์ตรวจ WIDE/Excel/guard, mock callback
├─ data/         รายชื่อบริษัท (`Companycode-name.xlsx`) และข้อมูลทดสอบ (xlsx ถูก gitignore)
└─ docs/         เอกสารออกแบบและคู่มือ
```

## รูปแบบไฟล์ใน `src/` (ตรวจจากโค้ดจริง)
- `src/` ไม่ใช่ package: ทุกไฟล์ import กันตรงๆ (`from approval_store import ...`) ไม่มี `__init__.py`
- ตัวเชื่อม DB `connect()` อยู่ที่ **`scripts/_db.py`** ไม่ใช่ใน `src/` ทุกไฟล์ใน `src/` ที่ใช้ DB เปิดด้วย bootstrap นี้:
  ```python
  _SRC = Path(__file__).resolve().parent
  sys.path.insert(0, str(_SRC.parent / "scripts"))
  sys.path.insert(0, str(_SRC))
  from _db import connect  # noqa: E402
  ```
- ขึ้นต้นด้วย `from __future__ import annotations` และ module docstring (อังกฤษ) อธิบายหน้าที่
- ชื่อ schema อ่านจาก `AZURE_SQL_SCHEMA` (default `approval`) แล้วประกอบเป็นชื่อตารางแบบ `f"[{_SCHEMA}].[approval_status]"`
- ไฟล์ที่รันตรงมี `main() -> int` และปิดท้ายด้วย `raise SystemExit(main())`

## แต่ละโมดูลใน `src/` อยู่ตรงไหนของ flow
| กลุ่ม | ไฟล์ | หน้าที่ |
|---|---|---|
| ส่งการ์ด (วันที่ 25) | `send_monthly.py`, `send_card.py` | วนทุกบริษัท / ทำ 1 บริษัท: clone snapshot → export Excel → ยิง PA → บันทึก `PENDING` |
| การ์ด | `card_builder.py`, `pa_client.py` | ปั้น Adaptive Card / ยิง Power Automate |
| รับผลอนุมัติ (callback) | `callback_app.py`, `approval_list.py`, `audit_store.py` | อ่านผลจาก SharePoint List `ApprovalLog` แล้ว authz + stamp + audit / idempotency + audit |
| State | `approval_store.py` | state machine ของ `approval_status` (conditional UPDATE) |
| รายวัน | `expire_and_resend.py`, `sync_routing_from_sharepoint.py` | หมดอายุ+ส่งใหม่ / List → `routing_rule` |
| สั่งมือ | `resubmit_card.py`, `manage_approver.py` | ส่งใหม่หลัง REJECT/EXPIRED / จัดการผู้อนุมัติ |
| Source | `source_discovery.py`, `source_registration.py`, `config_store.py`, `target_systems.py` | หา/ลงทะเบียน source จากบริษัท + System, อ่าน config |
| Snapshot | `snapshot_source.py`, `sharepoint_export.py` | clone `hr` ตอนส่งการ์ด / อัป Excel ขึ้น SharePoint |
| Merge (วันที่ 1) | `scan_unified.py`, `unified_load.py`, `wide_merge.py`, `wide_layout.py`, `snapshot_unified.py` | scan APPROVED → merge SCD2 → closure → snapshot รายเดือน, นิยามตาราง WIDE |
| Util | `error_text.py` | `safe_error()` เก็บเฉพาะชื่อ exception + SQLSTATE (ใช้ใน `unified_load`, `scan_load`) |
| **Legacy** | `scan_load.py`, `snapshot.py` | อย่าใช้ในงานใหม่ `scan_load`/`snapshot` เหลือไว้ให้เทสต์เดิมรัน |

หมายเหตุการแยกชั้น: `card_builder.py` เป็น pure Python ไม่แตะ DB · `approval_store.py` เป็นที่เดียวที่เปลี่ยนสถานะ `approval_status` ·
`target_systems.py` และ `wide_layout.py` (`TABLES`) เป็นที่เดียวที่กำหนดชื่อตาราง (whitelist ที่ใช้ต่อ SQL) ห้ามอ่านชื่อตารางจาก config
`wide_merge.py` เป็นขั้น merge ของ WIDE ที่ `unified_load.py` เรียกใช้

## `sql/`
- `schema.sql`, `wide_non_sap.sql`, `wide_sap.sql`, `approval_snapshot.sql`, `ops_freshness.sql`: DDL หลัก
- `migrate_*.sql`: migration รันซ้ำได้ เพิ่มไฟล์ใหม่ตามเรื่องที่แก้
- legacy: `non_sap_target.sql`, `sap_target.sql`, `ods_sources.sql`, `seed_source_hr.sql`, `target_hr_position.sql`

## `scripts/`
- ลงทะเบียน/จัดการ source: `register_wide_source.py`, `register_sap_companies.py`, `set_source_active.py`
- SharePoint List: `setup_sharepoint_lists.py`, `sp_*.py`
- DB: `connect_test.py`, `apply_schema.py`, `run_sql_file.py`, `gen_wide_ddl.py`
- ไฟล์ขึ้นต้น `_`: helper สำหรับดู state / ทดสอบ ไม่ใช่ส่วนของระบบ

## `scheduler/`
แต่ละงาน 1 wrapper (`run_daily_*.ps1`, `run_monthly_*.ps1`) เรียก script ใน `src/` ลงทะเบียนด้วย `register_tasks.ps1`
log อยู่ที่ `scheduler/logs/` (gitignore) `run_monthly_scan.ps1` เป็น legacy

## กติกาการวางไฟล์
- โค้ดระบบใหม่ → `src/` (flat, ชื่อ snake_case ตามหน้าที่) ใช้ bootstrap `sys.path` ด้านบน; entry point ที่รันตรงมี `argparse` และ `--dry-run` ถ้าเขียนข้อมูล
- SQL ใหม่ → `sql/` (DDL หลักหรือ `migrate_<เรื่อง>.sql`)
- เครื่องมือผู้ดูแลที่รันมือ → `scripts/`; helper ชั่วคราวใช้ prefix `_`
- เทสต์ regression → `tests/test_<เรื่อง>.py` (สคริปต์ที่รันตรง ไม่ใช่ pytest; พิมพ์บรรทัดสรุป `<n> passed, <m> failed`) แล้วเพิ่มใน `TESTS` ของ `tests/_run_all.py` ซึ่งเขียนผลลง `_runall_result.txt`; สคริปต์ตรวจ flow แบบ end-to-end → `sandbox/`
- งานอัตโนมัติใหม่ → wrapper ใน `scheduler/` + เพิ่มใน `register_tasks.ps1` + ตารางงานใน `README.md` และ `docs/system_overview.md`
- เอกสาร → `docs/` เป็นภาษาไทย; ลอจิกที่เปลี่ยนต้องอัปเดต `docs/system_overview.md`
- ห้าม commit: `.env`, `data/*.xlsx`, `_*.txt` (ผลทดสอบชั่วคราวที่ root), `*.log`, `scheduler/logs/`

## ชื่อที่ใช้ทั้งระบบ
- `source_key`: non-SAP = `NON_SAP_<ชื่อ>` (key `scg_employee_id`), SAP = `SAP_<รหัสบริษัท>` (key `personnel_number`)
- view ต้นทาง: `hr.v_non_sap_<ชื่อ>` / `hr.v_sap_<รหัส>`
- ภาพรายเดือน: `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>`
- cycle: `YYYY-MM` ของเดือนที่ส่งการ์ด
