# Team Approval POC — Azure SQL

ระบบให้เจ้าของข้อมูลของแต่ละบริษัท **อนุมัติข้อมูลพนักงาน** (จาก `datatank_thai.hr`) ผ่านการ์ดทุกเดือน ก่อนเข้าตารางปลายทาง
แล้วถ่ายภาพตารางปลายทางเป็นรายเดือน (`NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>`)

- state ทั้งหมดอยู่ใน **Azure SQL** รันด้วย **Python + pyodbc** ไม่ผูก Databricks
- ใครอนุมัติบริษัทไหน ตั้งใน **SharePoint List `Approver Config`** (1 แถว = 1 บริษัท) ไม่ต้องแก้โค้ด
- การ์ดส่งผ่าน **Power Automate**; PA บันทึกผลที่กดลง **SharePoint List `ApprovalLog`** แล้ว Python (`callback_app.py`) อ่านไปบันทึกลง DB ทุก 30 นาที (ไม่ต้องมี tunnel, รองรับผู้อนุมัติต่าง tenant)
- งานอัตโนมัติรันด้วย **Windows Task Scheduler** (`scheduler/`)

> อ่าน **[docs/system_overview.md](docs/system_overview.md)** ก่อน เป็นเอกสารหลักของลอจิกปัจจุบัน
> (flow, รหัสผลลัพธ์, state machine, guard) · คู่มือรันทีละงานอยู่ที่ **[HOW_TO_RUN.md](HOW_TO_RUN.md)**
> · ลำดับทดสอบอยู่ที่ **[sandbox/TEST_LADDER.md](sandbox/TEST_LADDER.md)**

---

## ภาพรวม

```
SharePoint List "Approver Config" ──(sync 05:30)──► approval.routing_rule   (owner / admin / active ต่อบริษัท)

hr.v_sap_<รหัส> / hr.v_non_sap_<ชื่อ>   (1 view = 1 source)
        │
วันที่ 25  send_monthly ─► clone snapshot ─► approval_snapshot_<non_sap|sap> + header
        │                   export Excel ─► SharePoint (ปุ่ม View records)
        └─► การ์ดถึง owner + admin ผ่าน Power Automate        approval_status = PENDING
                    │
              ผู้อนุมัติกด ─► PA ─► List ApprovalLog ─► callback_app ─► approval_status = APPROVED / REJECTED   (approval_log = audit)
              ทุกวัน: expire_and_resend (หมดอายุ 24 ชม. → ส่งใบใหม่ถึง owner + admin)
              ถูก REJECT: ผู้ดูแลสั่ง resubmit_card หลังแก้ข้อมูลใน hr
                    │
วันที่ 1  scan_unified ─► merge จาก snapshot เข้า dbo.non_sap_target / dbo.sap_target (SCD2)
                          ─► ปิดบริษัท (closure) ─► snapshot dbo.NON_SAP_<yyyyMM> / dbo.SAP_<yyyyMM>
```

**cycle = เดือนที่ส่งการ์ด** (ส่ง 25 พ.ย. = cycle `2026-11`) และ merge วันที่ 1 ธ.ค. ด้วย `--cycle 2026-11`

| งานอัตโนมัติ (Task) | เวลา | สคริปต์ |
|---|---|---|
| `ApprovalSyncConfigDaily` | ทุกวัน 05:30 | `src/sync_routing_from_sharepoint.py` |
| `ApprovalExpireResendDaily` | ทุกวัน 06:00 | `src/expire_and_resend.py` |
| `ApprovalSendMonthly` | วันที่ 25 06:30 | `src/send_monthly.py` |
| `ApprovalUnifiedMonthly` | วันที่ 1 03:00 | `src/scan_unified.py` (cycle = เดือนก่อนหน้า) |
| `ApprovalSnapshotRetentionMonthly` | **ปิดไว้** (ไม่ลงทะเบียนโดยค่าเริ่มต้น) | `src/retention_snapshot_tables.py` — ลบ `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` ที่ครบ 1 ปี เปิดด้วย `register_tasks.ps1 -EnableSnapshotRetention` |

escalate (`ApprovalEscalateAdminDaily`) เลิกใช้และลบโค้ดแล้ว: การ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว

---

## โครงสร้างข้อมูล (WIDE)

ตารางปลายทางและ snapshot มีคอลัมน์เหมือนตารางใน `hr` ตรงๆ (non-SAP 69 คอลัมน์ข้อมูล, SAP 312) ไม่มี view แปลง

| ตาราง | หน้าที่ |
|---|---|
| `dbo.non_sap_target`, `dbo.sap_target` | ปลายทาง SCD type 2 (ทุกบริษัทของระบบนั้น แยกด้วย `source_key`) |
| `approval.approval_snapshot_header` + `approval_snapshot_non_sap` / `_sap` | ภาพของ `hr` ตอนส่งการ์ด (merge อ่านจากภาพนี้) |
| `dbo.NON_SAP_<yyyyMM>`, `dbo.SAP_<yyyyMM>` | ภาพรายเดือนของตารางปลายทาง (ทุกแถว `is_active=1`) |
| `approval.approval_status`, `approval_log` | state ของการ์ด / audit + idempotency ของ callback |
| `approval.source_registry`, `routing_rule`, `routing_rule_history` | source ที่ลงทะเบียน / ผู้อนุมัติต่อบริษัท / ประวัติการแก้ |
| `approval.scan_load_log`, `ops.source_load_status` | log การ merge/snapshot / สถานะโหลดล่าสุดต่อ source+company |

source = 1 view ใน `hr`: `hr.v_non_sap_<ชื่อ>` → `NON_SAP_<ชื่อ>`, `hr.v_sap_<รหัสบริษัท>` → `SAP_<รหัส>` ระบบหา source เองจากรหัสบริษัท + System
ใน List แล้วลงทะเบียนให้อัตโนมัติ (ดู `docs/wide_layout.md`)

โครงแบบเก่า (7 คอลัมน์ + `attributes_json`, ตาราง `*_old7`, `scan_load.py`, `snapshot.py`, `hr_position_target`) เป็น **legacy** เหลือไว้ให้เทสต์เดิมรันเท่านั้น
และ `HR_POSITION` เป็น source ทดสอบที่เลิกใช้แล้ว

---

## โครงสร้างโฟลเดอร์

```
Approval_POC/
├─ README.md · HOW_TO_RUN.md · requirements.txt · .env.example
├─ src/                          โค้ดระบบ
│  ├─ send_monthly.py            วันที่ 25: ส่งการ์ดใบแรกให้ทุกบริษัทที่ active
│  ├─ send_card.py               1 บริษัท: clone snapshot → export Excel → ยิง PA → บันทึก PENDING
│  ├─ card_builder.py · pa_client.py   ปั้น Adaptive Card / ยิง Power Automate
│  ├─ callback_app.py            อ่านผล APPROVE/REJECT จาก SharePoint List (authz + stamp) · audit_store.py (idempotency + audit)
│  ├─ approval_store.py          state machine ของ approval_status (conditional UPDATE)
│  ├─ expire_and_resend.py      งานรายวัน   · resubmit_card.py (ส่งใหม่หลัง REJECT/EXPIRED, สั่งมือ)
│  ├─ sync_routing_from_sharepoint.py   List → routing_rule   · source_discovery.py · source_registration.py
│  ├─ snapshot_source.py         clone ตอนส่งการ์ด            · sharepoint_export.py (Excel → SharePoint)
│  ├─ scan_unified.py            วันที่ 1: scan APPROVED → merge → closure → snapshot
│  ├─ unified_load.py · wide_merge.py · wide_layout.py   engine merge + นิยามตาราง WIDE
│  ├─ snapshot_unified.py        snapshot รายเดือน   · retention_snapshot_tables.py   ลบ snapshot ครบ 1 ปี
│  ├─ config_store.py · target_systems.py · error_text.py · manage_approver.py
│  └─ scan_load.py · snapshot.py       [legacy] เส้นทาง CANONICAL เดิม
├─ sql/                          schema.sql, wide_non_sap.sql, wide_sap.sql, approval_snapshot.sql, ops_freshness.sql, migrate_*.sql
├─ scripts/                      เครื่องมือ: ลงทะเบียน source, จัดการ SharePoint List (sp_*), สร้าง DDL, helper ทดสอบ (ขึ้นต้น _)
├─ scheduler/                    wrapper .ps1 + register_tasks.ps1 (ดู scheduler/README.md)
├─ legacy_callback/              ทางรับผล HTTP เดิม (FastAPI + tunnel) เก็บไว้ใช้เมื่อจำเป็น ดู legacy_callback/README.md
├─ run/                          สคริปต์ช่วยรันมือ (บางตัว legacy ดู HOW_TO_RUN.md)
├─ tests/                        เทสต์ regression ต่อ Azure SQL จริง
├─ sandbox/                      test ladder, สคริปต์ตรวจ WIDE/Excel/guard, mock callback
├─ data/Companycode-name.xlsx    รายชื่อบริษัท (ชื่อ, ชื่อย่อ, SAP หรือไม่)
└─ docs/                         เอกสาร (ดูด้านล่าง)
```

### เอกสาร

| ไฟล์ | เนื้อหา |
|---|---|
| `docs/system_overview.md` | **ลอจิกทั้งระบบ**: flow, รหัสผล, state machine, guard, ข้อจำกัด |
| `docs/wide_layout.md` | โครงสร้าง WIDE, เพิ่ม/ลดบริษัท, เมื่อ `hr` เพิ่มลดคอลัมน์ |
| `docs/schema_reference.md` | ทุกตาราง ทุกคอลัมน์ ทุก constraint |
| `docs/flow_reference.md` | รายละเอียดแต่ละ flow (ส่ง, callback, expire, resubmit, retention) |
| `docs/design_unified_target.md`, `docs/design_approval_snapshot.md` | ดีไซน์ merge (SCD2) และ snapshot ตอนส่งการ์ด |
| `docs/unified_operations_guide.md` | คู่มือผู้ดูแล: merge, snapshot, log, freshness, แก้ปัญหา |
| `docs/log_flow.md`, `docs/log_logic_detail.md` | ตาราง log ทุกตัว |
| `docs/sharepoint_config_list_setup.md` | ตั้งค่า List `Approver Config` และสิทธิ์ |
| `docs/sharepoint_export_setup.md` | ตั้งค่าอัปโหลด Excel (Graph app-only) |
| `docs/sharepoint_results_setup.md` | ตั้ง List `ApprovalLog` + แก้ flow ของ Power Automate (ทางรับผลหลัก) |
| `docs/design_retention.md`, `docs/design_scan_load.md` | retention (snapshot รายเดือน) · scan/load แบบ legacy |
| `docs/test_results_events.md` | ผลทดสอบรายเหตุการณ์และปัญหาที่เคยเจอ |
| `docs/secret_rotation_checklist.md` | ขั้นตอนเปลี่ยนความลับ |

---

## เริ่มต้น (ทำตามลำดับ)

### ก้าว 0 — เตรียมเครื่อง
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
ลง **ODBC Driver 18 for SQL Server** (`winget install Microsoft.msodbcsql.18`)
macOS: ต้อง `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` ก่อนต่อ DB และใช้ `.venv/bin/python` แทน `py`

### ก้าว 1 — ตั้งค่า `.env`
```powershell
Copy-Item .env.example .env
```
ค่าที่ต้องมี: `AZURE_SQL_*`, `POWER_AUTOMATE_FLOW_URL`, `SP_TENANT`, `SP_SITE_URL`, `SP_CLIENT_ID`, `SP_CLIENT_SECRET`
(และ `SP_DOC_LIBRARY` / `SP_ROOT_FOLDER` สำหรับ Excel; `SP_RESULT_LIST`, `MAIL_SENDER`, `ADMIN_ALERT_EMAIL` สำหรับรับผลอนุมัติและอีเมลผล) · ตัวเลือก: `SYNC_ALLOWED_DOMAINS`, `EXPORT_HIDE_COLUMNS`, `SCAN_DELETE_PCT`, `SCAN_DELETE_MIN`
> `.env` ถูก gitignore ห้าม commit ค่าจริง

### ก้าว 2 — เปิด firewall Azure SQL
Azure Portal → SQL Server → Networking → เพิ่ม IP ของเครื่อง/egress จริง (ถ้าอยู่หลัง proxy/VPN IP อาจไม่ตรงกับที่ DBeaver ใช้)

### ก้าว 3 — สร้างตารางและลงทะเบียน
```powershell
py scripts/connect_test.py              # ควรเห็น Connected OK
py scripts/apply_schema.py              # สร้างตารางใน schema approval (sql/schema.sql)
```
รัน SQL ตามลำดับ (รันซ้ำได้) ด้วย `py scripts/run_sql_file.py <ไฟล์>`:

| ลำดับ | ไฟล์ | หน้าที่ |
|---|---|---|
| 1 | `sql/target_hr_position.sql` | สร้าง `approval.scan_load_log` และ `approval_status.loaded_at` / `load_status` สำหรับ DB ที่สร้างก่อนที่ `schema.sql` จะรวมส่วนนี้ ไฟล์นี้แก้ PK และ seed `dbo.hr_position` ด้วย จึงต้องรัน `sql/seed_source_hr.sql` ก่อน DB ใหม่ที่รัน `apply_schema.py` แล้วข้ามได้ |
| 2 | `sql/migrate_scan_load_log_collation.sql` | `scan_load_log` + คอลัมน์ `source_key` (CS_AS) |
| 3 | `sql/ops_freshness.sql` | `ops.source_load_status` + views |
| 4 | `sql/approval_snapshot.sql` | `approval_snapshot_header` (+ ตาราง 7 คอลัมน์แบบ legacy); ไฟล์รายงานสถานะ RCSI/snapshot isolation ซึ่งต้องเปิดก่อน deploy |
| 5 | `sql/migrate_registry_layout.sql` | `source_registry.layout` |
| 6 | `sql/wide_non_sap.sql`, `sql/wide_sap.sql` | ตาราง WIDE (ไม่ต้องมี `hr` ตอนติดตั้ง) |
| 7 | `sql/migrate_approval_log_ignored.sql` | เพิ่มค่า `IGNORED` ให้ `approval_log` (DB ที่สร้างก่อนหน้านี้ต้องรัน) |
| 8 | `sql/migrate_freshness_all_systems.sql` | `ops.v_source_freshness` ครอบคลุม SAP (DB ที่สร้างก่อนหน้านี้ต้องรัน) |
| 9 | `sql/migrate_company_name.sql` | `routing_rule.company_name` / `company_short_name` / `source_system` และ `approval_status.company_name` (DB ที่สร้างก่อนหน้านี้ต้องรัน) |
| 10 | `sql/migrate_unique_card_per_company.sql` | unique index `UX_status_one_card_per_company` (1 บริษัท = 1 การ์ดต่อรอบ) ต้องไม่มีคู่ซ้ำอยู่ก่อน (DB ที่สร้างก่อนหน้านี้ต้องรัน) |
| 11 | `sql/migrate_routing_rule_history.sql` | `approval.routing_rule_history` เก็บประวัติเปลี่ยน owner/admin ที่ sync เขียน (DB ที่สร้างก่อนหน้านี้ต้องรัน) |
| 12 | `sql/migrate_status_sent_to_older_cycle.sql` | `approval_status.sent_to` + `load_status` `SKIPPED_OLDER_CYCLE` (DB ที่สร้างก่อนหน้านี้ต้องรัน) |

DB ใหม่: `apply_schema.py` สร้าง 7 ตารางใน schema `approval` (`approval_status`, `approval_log`, `source_registry`, `routing_rule`, `target_field_map`, `scan_load_log`, `routing_rule_history`) พร้อมคอลัมน์ `load_status` / `company_name` / `source_system` และ unique index ของการ์ดต่อบริษัทในครั้งเดียว แถว 1, 9, 10, 11 จึงเป็นของ DB ที่สร้างไว้ก่อนหน้านี้ (รันซ้ำได้ ไม่ทำอะไรถ้ามีแล้ว)

legacy (เฉพาะถ้าจะรันเทสต์ CANONICAL เดิม): `sql/non_sap_target.sql`, `sql/sap_target.sql`, `sql/ods_sources.sql`, `sql/seed_source_hr.sql`, `sql/target_hr_position.sql`
ตารางใน `hr` ที่ทีม data โหลด + view `v_*` ต้องมีก่อนลงทะเบียน source

### ก้าว 4 — สร้าง List และใส่บริษัท
```powershell
py scripts/setup_sharepoint_lists.py --dry-run     # ดูก่อน (รันกับ List ใหม่เท่านั้น)
py scripts/sp_seed_companies.py --owner someone@example.com --dry-run   # ใส่ทุกบริษัทจาก data/Companycode-name.xlsx เป็นแถวปิด
py src/sync_routing_from_sharepoint.py             # List → routing_rule (ลงทะเบียน source ให้เอง)
```
จากนั้นใน List: ใส่ owner/admin จริง แล้วตั้ง `Active = Yes` ของบริษัทที่จะใช้ ดู `docs/sharepoint_config_list_setup.md`

### ก้าว 5 — ทดสอบ
```powershell
py tests/_run_all.py                                  # 11 ชุด regression
py sandbox/_verify_wide_flow.py --shape non_sap       # WIDE: clone → merge → เปลี่ยน/ลบ → closure → snapshot
py sandbox/_verify_wide_flow.py --shape sap
```
ลำดับและรายละเอียดทุกสคริปต์: `sandbox/TEST_LADDER.md`

### ก้าว 6 — ตั้งให้รันอัตโนมัติ
```powershell
# PowerShell แบบ Administrator
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
```
ดู `scheduler/README.md` · ผลอนุมัติอ่านโดย task `ApprovalPollResults` (ทุก 30 นาที) และ `ApprovalCloseCycleMonthly` (วันที่ 1 06:00) ไม่ต้องเปิด callback/tunnel

---

## ใช้งานประจำ

| ต้องการ | ทำอย่างไร |
|---|---|
| เพิ่มบริษัท / เปลี่ยน owner / admin | แก้แถวใน List (ถ้าบริษัทยังไม่มีแถว: `scripts/sp_add_company_row.py`) แล้วรอ sync 05:30 หรือรัน `py src/sync_routing_from_sharepoint.py` ดูผลที่ช่อง `SyncMessage` |
| หยุดส่งการ์ดของบริษัท | ตั้ง `Active = No` (`scripts/sp_set_active.py --company C --no`) แล้ว sync |
| ปิดบริษัทจริง | ตั้ง `routing_rule.closed_from_cycle` ขณะ rule ยัง active → รัน `scan_unified` ของรอบนั้น → ค่อยตั้ง `Active = No` (`docs/wide_layout.md` หัวข้อ 11) |
| การ์ดถูก REJECT / ค้าง EXPIRED | ให้ทีม data แก้ `hr` แล้ว `py src/resubmit_card.py --source-key K --routing-value C --cycle YYYY-MM` (`HOW_TO_RUN.md` หัวข้อ 4.1) |
| ดูสถานะการ์ด/log | SQL ใน `HOW_TO_RUN.md` หัวข้อ 8 |
| ส่งการ์ด/รัน merge ด้วยมือ | `HOW_TO_RUN.md` หัวข้อ 4-7 |

---

## สิ่งที่ต้องทำก่อนขึ้น production

- **ความลับ:** เปลี่ยน `POWER_AUTOMATE_FLOW_URL`, `SP_CLIENT_SECRET` ที่เคยใช้ตอนทดสอบ (`docs/secret_rotation_checklist.md`)
- **ผลอนุมัติ:** จำกัดสิทธิ์ List `ApprovalLog` ให้ connection ของ Power Automate เพิ่มแถวได้อย่างเดียว (ความถูกต้องของ `responder_email` พึ่งสิทธิ์นี้ ดู `docs/sharepoint_results_setup.md`)
- **สิทธิ์และ masking ของตารางปลายทาง:** ตอนนี้ตาราง `non_sap_target` / `sap_target` เก็บคอลัมน์ละเอียดอ่อนครบ (เลขบัตร ภาษี ธนาคาร เงินเดือน) ยังไม่ได้ตั้งสิทธิ์/masking; ไฟล์ Excel ซ่อนคอลัมน์เหล่านี้แล้ว แต่ต้องตั้งสิทธิ์โฟลเดอร์ `Approval_Exports` ใน SharePoint
- **ยังไม่ได้ทดสอบ:** Windows Task Scheduler จริง และการกดการ์ดใน Teams ผ่าน tunnel จริง (ที่ผ่านมาจำลองการกดผ่าน callback ในเครื่อง)
- **ข้อจำกัดที่รู้:** ดู `docs/system_overview.md` หัวข้อ 10
