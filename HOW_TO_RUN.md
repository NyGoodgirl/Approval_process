# วิธีรันระบบ Approval — คู่มือใช้งาน

คู่มือรันทีละงาน สำหรับเครื่องที่ setup เสร็จแล้ว (ถ้ายังไม่ setup ดู `README.md`) ลอจิกของแต่ละงานอยู่ที่ `docs/system_overview.md`

- คำสั่งเขียนแบบ Windows (`py ...`) บน macOS/Linux ใช้ `.venv/bin/python ...` แทน และต้อง `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` (macOS) ก่อนต่อ DB
- งานที่ scheduler รันให้อัตโนมัติอยู่ใน `scheduler/README.md` หัวข้อด้านล่างเป็นวิธีรัน **ด้วยมือ**
- ลำดับ 1 รอบ: **sync → (25) ส่งการ์ด → กด → (ทุกวัน) expire/resend → (1) scan_unified** · ถูก REJECT = ผู้ดูแลสั่ง `resubmit_card`

เช็กว่าต่อ DB ได้:
```powershell
py scripts\connect_test.py        # ควรเห็น Connected OK
```

---

## 1. จัดการบริษัทและผู้อนุมัติ (SharePoint List)

ผู้อนุมัติของแต่ละบริษัทตั้งใน List `Approver Config` (1 แถว = 1 บริษัท ไม่มีช่อง Source ระบบหาเอง) แล้ว sync เข้า `routing_rule`

| ต้องการ | วิธี |
|---|---|
| ใส่ทุกบริษัทจาก `data/Companycode-name.xlsx` เป็นแถวปิด | `py scripts\sp_seed_companies.py --owner <อีเมลตัวแทน> [--dry-run]` (ข้ามบริษัทที่มีแถวแล้ว; owner ตัวแทนใช้เมื่อ xlsx ไม่มี Data Owner — ต้องแก้เป็นเจ้าของจริงก่อนเปิดบริษัท) |
| เพิ่ม 1 บริษัท | `py scripts\sp_add_company_row.py --company 6590 --owner a@example.com --admin b@example.com [--inactive] [--dry-run]` |
| เปิด/ปิดบริษัท | `py scripts\sp_set_active.py --company 6590 --yes` หรือ `--no` (`--all-companies` = ทุกแถว) |
| ตั้ง/ล้าง admin | `py scripts\sp_set_admin.py --company 6590 --admin b@example.com` · `--clear` · `--all-companies --admin ...` |
| ลบแถว | `py scripts\sp_delete_row.py --company 0750` (ดูก่อน) แล้วเติม `--yes` (ปฏิเสธถ้าแถวยัง Active) |

แล้ว sync (ปกติ scheduler รัน 05:30 ทุกวัน):
```powershell
py src\sync_routing_from_sharepoint.py --dry-run      # ดูแผน ไม่เขียน DB/List
py src\sync_routing_from_sharepoint.py                # เขียน routing_rule + เขียนผลกลับช่อง SyncStatus/SyncMessage
```
- ผลต่อแถวอ่านที่ช่อง `SyncMessage` ของ List: `synced; Source=SAP_0250` = ผ่าน · ข้อความอื่น = ถูกปฏิเสธ (ไม่แตะ `routing_rule`)
- ตัวเลือก: `--no-auto-register` (ไม่ลงทะเบียน source ให้เอง), `--deactivate-missing` (ปิด rule ที่ไม่อยู่ใน List แล้ว)
- ต้องมีข้อมูลของบริษัทใน `hr` (view `v_sap_<รหัส>` / `v_non_sap_<ชื่อ>`) ก่อน ไม่งั้นแถวถูกปฏิเสธ "ไม่พบข้อมูลของบริษัท ..." และ sync รอบถัดไปจะผ่านเองเมื่อข้อมูลเข้า
- ลงทะเบียน source ด้วยมือ (view ชื่อไม่ตรงแบบแผน): `py scripts\register_wide_source.py --source-key X --system SAP --view hr.v_xxx --id-col personnel_number [--dry-run]` · SAP ทุกบริษัท: `py scripts\register_sap_companies.py` · ปิด/เปิด source: `scripts\set_source_active.py` · ถอน source ที่ไม่มีอะไรอ้างอิง: `scripts\unregister_unused_source.py`
- ดูรายละเอียดและการปิดบริษัทจริง: `docs/wide_layout.md` หัวข้อ 5 และ 11, `docs/sharepoint_config_list_setup.md`

---

## 2. รับผลที่กดการ์ด (อ่านจาก SharePoint List)
ไม่ต้องเปิด server หรือ tunnel: Power Automate เก็บผลที่กดไว้ใน List `ApprovalLog` แล้ว Python อ่านทุก 30 นาที
```powershell
py src\callback_app.py --dry-run          # ดู item ที่รอ ไม่เขียน DB/List ไม่ส่งอีเมล
py src\callback_app.py                    # ประมวลผลหนึ่งรอบ (บันทึก DB + อีเมล [Recorded]/[Not Recorded] + ลบ item)
py src\callback_app.py --close-cycle auto # ปิดรอบ: ลบ item ที่ค้างของเดือนก่อน (วันที่ 1 06:00)
```
- ตั้งเวลาอัตโนมัติด้วย `scheduler\register_tasks.ps1` (`ApprovalPollResults` ทุก 30 นาที, `ApprovalCloseCycleMonthly` วันที่ 1 06:00)
- ต้องมี `SP_*` (Graph app-only) ใน `.env`; ตั้ง `MAIL_SENDER` และ `ADMIN_ALERT_EMAIL` เพื่อให้ส่งอีเมลผลและแจ้งผู้ดูแล (ว่าง = ไม่ส่งอีเมล)
- ตั้งค่า List และ flow ของ Power Automate: `docs/sharepoint_results_setup.md` · ลอจิก: `docs/system_overview.md` หัวข้อ 6
- ทาง HTTP เดิม (uvicorn + tunnel) อยู่ที่ `legacy_callback/` ไม่ได้ใช้ในระบบหลัก
ผลการ์ดที่กดขึ้น `APPROVED`/`REJECTED` ใน `approval_status` และ `approval_log` (เหตุผลของการ์ดที่ไม่ถูกบันทึกอยู่ใน `error_type`)
---

## 3. ส่งการ์ด

### 3.1 งานรายเดือน (วันที่ 25) — ทุกบริษัทที่ active
```powershell
py src\send_monthly.py --cycle 2026-11 --dry-run      # ดูแผนเท่านั้น (ไม่เขียนอะไร)
py src\send_monthly.py --cycle 2026-11                # ส่งจริง; ไม่ใส่ --cycle = เดือนปัจจุบัน
py src\send_monthly.py --cycle 2026-11 --source-key SAP_0250      # จำกัด 1 source
```
- ข้ามบริษัทที่ปิดแล้ว (`closed_from_cycle <= cycle`) หรือมีการ์ดของ cycle นี้แล้ว (รันซ้ำปลอดภัย)
- ต่อบริษัท: clone snapshot จาก `hr` → export Excel ขึ้น SharePoint → ส่งการ์ดถึง owner และ admin พร้อมกัน → บันทึก `PENDING`
- exit code: 0 ส่ง/ข้ามครบ · 1 มีบริษัทล้ม · 2 fatal

### 3.2 ส่ง 1 บริษัท
ใช้ได้เฉพาะบริษัทที่ **ยังไม่มีการ์ดของรอบนั้น** ถ้ามีแล้วระบบปฏิเสธก่อนส่ง (ไม่มีการ์ดหลุดถึงผู้รับ) และบอกคำสั่งที่ควรใช้:
PENDING → รอ `expire_and_resend` หรือ `run\_manual_resend.py` · REJECTED/EXPIRED → `resubmit_card.py` (หัวข้อ 4.1) · APPROVED → จบแล้ว ห้ามส่งทับ
```powershell
py src\send_card.py --source-key SAP_0250 --routing-value 0250 --cycle 2026-11
py src\send_card.py ... --no-export-view              # ไม่ export Excel (ส่งการ์ดไม่มีปุ่ม View)
py src\send_card.py ... --expiry-hours 0              # ให้หมดอายุทันที (ทดสอบ resend)
```
> `send_card --dry-run` (หรือ `DRY_RUN=1`) = **ดูแผนอย่างเดียว** เหมือน --dry-run ของงานอื่น: ไม่ clone snapshot ไม่บันทึกการ์ด ไม่ยิง PA ไม่ export
> พิมพ์ JSON แผน (`status` = `PLANNED`/`WOULD_FAIL`, ผู้รับ, `rows_in_hr_now`, `columns_match`, ชื่อไฟล์ Excel, `existing_card`, `problems`) exit 0 เมื่อ `PLANNED`, 1 เมื่อ `WOULD_FAIL`
> ถ้าต้องการสร้างการ์ดจริงโดยไม่ยิง PA (ทดสอบ DB) ใช้ `--no-send`: clone snapshot + บันทึก `PENDING` จริง ทำให้ `send_monthly` ข้ามบริษัทนั้นของ cycle นั้น (ล้างด้วย `scripts\_undo_dry_run_card.py`). สองแฟล็กนี้ใช้พร้อมกันไม่ได้

ไม่มี `--request-id`: ระบบประกอบ `request_id` เป็น `<source_key>:<routing_value>` (1 บริษัท = 1 การ์ดต่อ cycle)

### 3.3 ไฟล์ Excel (ปุ่ม View records)
เปิดอัตโนมัติตอนส่งจริง (ตั้งค่า `docs/sharepoint_export_setup.md`) ชื่อไฟล์ `{source_key}_{company}_{cycle}.xlsx` ใต้ `{SP_ROOT_FOLDER}/{cycle}/`
ทำด้วยมือ: `py src\sharepoint_export.py --source-key SAP_0250 --routing-value 0250 --cycle 2026-11`
ซ่อนคอลัมน์ละเอียดอ่อนเป็นค่าเริ่มต้น เปลี่ยนด้วย `EXPORT_HIDE_COLUMNS=col1,col2` (`-` = ไม่ซ่อน)

---

## 4. งานรายวัน: หมดอายุ + ส่งใหม่

```powershell
py src\expire_and_resend.py --dry-run                 # ดูแผน: ใบไหนจะหมดอายุ/ส่งใหม่ (ไม่แก้ DB ไม่ส่งอะไร)
py src\expire_and_resend.py                           # ทำจริง: EXPIRED → ส่งใบใหม่ card_version+1 (ยิง PA)
py src\expire_and_resend.py --no-send                 # ทำกับ DB จริงแต่ไม่ยิง PA (ทดสอบเท่านั้น)
py src\expire_and_resend.py --now 2026-11-26T12:00:00+07:00 --source-key SAP_0250     # จำลองเวลา

```
- การ์ดอายุ 24 ชม.; หมดแล้วส่งใหม่จนถึงก่อนวันที่ 1 ของเดือนถัดจาก cycle หลังจากนั้นค้างเป็น `EXPIRED` ไม่ส่งใหม่
- การ์ดใบใหม่ส่งถึง owner และ admin พร้อมกันเสมอ จึงไม่มี escalate (ลบ `src/escalate_to_admin.py` และคอลัมน์ `approval_status.escalated_at` ออกแล้ว)
- ปิด source ที่เลิกใช้โดยไม่ส่งใหม่: `py scripts\expire_pending_of_source.py --source-key X`
- exit code: **0** ทุกใบสำเร็จ (หรือไม่มีใบให้ทำ, `--dry-run`, ใบที่แพ้ race ไม่นับเป็น error) · **1** มี resend ล้มอย่างน้อย 1 ใบ
  - ใบที่ล้ม **ค้างเป็น `EXPIRED`** และงานวันถัดไปจะไม่หยิบใบนี้อีก (ไม่ retry อัตโนมัติ)
  - ใน `errors` ของ JSON สรุปมี `card_left: EXPIRED` และ `fix` เป็นคำสั่ง `resubmit_card` ที่พร้อมรัน แก้สาเหตุก่อน (เช่น rule ปิด, `POWER_AUTOMATE_FLOW_URL` ผิด) แล้วรันคำสั่งนั้น (หัวข้อ 4.1)

### 4.1 ส่งใหม่หลัง REJECT / EXPIRED (ผู้ดูแลสั่งเอง)
```powershell
py src\resubmit_card.py --source-key SAP_0750 --routing-value 0750 --cycle 2026-11 --dry-run    # ดูแผน
py src\resubmit_card.py --source-key SAP_0750 --routing-value 0750 --cycle 2026-11              # ส่งจริง
py src\resubmit_card.py ... --no-send                                                           # ทำกับ DB แต่ไม่ยิง PA (ทดสอบ)
```
- ใช้เมื่อการ์ดของรอบเป็น `REJECTED` หรือ `EXPIRED` (รวมที่ค้างหลังวันที่ 1) ไม่มีระบบส่งใหม่ให้เอง เพราะ REJECT แปลว่าต้องแก้ข้อมูลใน `hr` ก่อน
- ส่งเป็น `card_version+1` ด้วย snapshot ใหม่ของ `hr` ณ ตอนนั้น ถึง owner และ admin; การ์ดกลับเป็น `PENDING`
- ผล: `RESUBMITTED` / `PLANNED` / `NOT_FOUND` / `NOT_RESUBMITTABLE` (การ์ดยัง PENDING หรือ APPROVED แล้ว) / `RACE_LOST` · rule ต้องยัง active
- หลัง owner อนุมัติ: `py src\scan_unified.py --cycle 2026-11` (รอบเดิม) และถ้าตารางรายเดือนของรอบนั้นมีแล้ว `py src\snapshot_unified.py --cycle 2026-11 --overwrite`

---

## 5. วันที่ 1: merge เข้าตารางปลายทาง + snapshot รายเดือน

```powershell
py src\scan_unified.py --cycle 2026-11 --dry-run                  # ดูแผน
py src\scan_unified.py --cycle 2026-11                            # ทำจริง
py src\scan_unified.py --cycle 2026-11 --cutoff 2026-12-01T00:00:00+07:00    # โหลดเฉพาะที่กดก่อนเวลานี้
py src\scan_unified.py --cycle 2026-11 --no-snapshot              # ไม่ถ่าย snapshot รายเดือน
```
`--cycle` ต้องเป็น **เดือนที่ส่งการ์ด** (ไม่ใช่เดือนปัจจุบัน) ลำดับ: หยิบ APPROVED → merge จาก snapshot ที่ผู้อนุมัติเห็น → ปิดบริษัท → snapshot รายเดือน
exit code: **0** เรียบร้อย · **1** มี merge/closure/snapshot ล้ม · **2** merge สำเร็จแต่ snapshot รายเดือน BLOCKED
(wrapper ของ scheduler: `scheduler\run_monthly_unified.ps1` ใช้เดือนก่อนหน้าเป็น cycle ถ้าไม่ใส่ `-Cycle`)

### เรียก engine ตรง (debug)
```powershell
py src\unified_load.py --cycle 2026-11 --closures            # รันงานปิดบริษัทของ cycle นี้
py src\unified_load.py --cycle 2026-11 --all [--system SAP]  # merge ทุกคู่ที่ active (ใช้ card_version=1 ไม่ผ่านการอนุมัติ ไม่ update load_status — debug เท่านั้น)
py src\unified_load.py --source-key SAP_0250 --company 0250 --cycle 2026-11 [--dry-run]
```

### snapshot รายเดือนอย่างเดียว
```powershell
py src\snapshot_unified.py --cycle 2026-11                    # ทุกระบบที่มีบริษัท active (skip ถ้ามีตารางแล้ว)
py src\snapshot_unified.py --cycle 2026-11 --system SAP       # เฉพาะระบบ (ถ่ายแม้ไม่มี rule active)
py src\snapshot_unified.py --cycle 2026-11 --overwrite        # ทับตารางเดิม (atomic swap)
py src\snapshot_unified.py --cycle 2026-11 --force            # ข้าม guard ความครบ (ยืนยันโดยคน)
```
- ผล: `dbo.NON_SAP_202611` / `dbo.SAP_202611` = ทุกแถว `is_active=1` ของ `non_sap_target` / `sap_target` (ทุกบริษัท รวมแถว DELETED)
- guard: ทุกคู่ (source, company) ที่ active ต้องมีผลสำเร็จของ cycle นี้ ไม่ครบ → `SNAPSHOT_BLOCKED` พร้อมรายชื่อ แบ่ง A (ยังไม่มีผล เช่น ยังไม่กด/ถูก REJECT) · B (โหลดไม่สำเร็จ) · C (เคย LOADED แต่รอบนี้ว่าง)
- exit code: 0 สำเร็จ/SKIPPED · 2 BLOCKED · 1 FAILED

### ปิดบริษัท
1. ตั้ง `closed_from_cycle` ขณะ rule ยัง active (ไม่มีช่องใน List ต้อง SQL มือ):
   `UPDATE approval.routing_rule SET closed_from_cycle='2027-02' WHERE source_key='SAP_0750' AND routing_value='0750';`
2. `scan_unified` ของรอบนั้นมาร์คทุกแถว ACTIVE เป็น `DELETED` (ผล `CLOSED`) และ `send_monthly` ข้ามบริษัทนี้ตั้งแต่รอบนั้น
3. หลังเห็น `CLOSED` แล้วค่อยตั้ง `Active = No` ใน List

---

## 6. ลบ snapshot รายเดือนที่ครบ 1 ปี (retention)
> **ปิดไว้ก่อน:** `register_tasks.ps1` ไม่ลงทะเบียน `ApprovalSnapshotRetentionMonthly` ให้ (เปิดด้วย `-EnableSnapshotRetention`) เพราะ `DROP TABLE` กู้คืนไม่ได้ ลอง `--dry-run` ก่อน

```powershell
py src\retention_snapshot_tables.py --dry-run     # แสดงตารางที่จะลบ
py src\retention_snapshot_tables.py [--months 12]
```
`DROP TABLE` เฉพาะ `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>` ที่ครบ 12 เดือนขึ้นไป (ขั้นต่ำ 12) ไม่แตะตารางอื่น

---

## 7. จัดการผู้อนุมัติใน DB โดยตรง (ไม่แนะนำ)

`py src\manage_approver.py show|add|change-approver|set-inactive ...` แก้ `routing_rule` ตรงๆ **sync รายวันจะเขียนทับตาม List** ใช้ List เป็นที่เดียวเพื่อไม่ให้ค่าขัดกัน

---

## 8. ดูสถานะใน DB

```sql
-- สถานะการ์ดของรอบหนึ่ง (waiting = รอใครกด, action = SENT/RESEND/EXPIRED/RESPONDED)
SELECT cycle_id, request_id, status, card_version, record_count, load_status, responder_role,
       expires_at
FROM approval.approval_status WHERE cycle_id = '2026-11' ORDER BY request_id;

-- ใครกด/ผลการกดทุกครั้ง (IGNORED = กดแล้วไม่เปลี่ยนอะไร เหตุผลอยู่ที่ error_type)
SELECT received_at, request_id, card_version, decision, responded_by, responder_role,
       acted_on_behalf_of, processing_status, error_type
FROM approval.approval_log WHERE cycle_id = '2026-11' ORDER BY received_at;

-- log merge / closure / snapshot ของรอบ
SELECT log_id, source_key, company_code, result, source_count, inserted_count, updated_count,
       deleted_count, nochange_count, error_message, finished_at
FROM approval.scan_load_log WHERE cycle_id = '2026-11' ORDER BY log_id;

-- ผู้อนุมัติที่ใช้อยู่ + ปิดบริษัท
SELECT source_key, routing_value, approver_upn, admin_upn, source_system, active, closed_from_cycle
FROM approval.routing_rule ORDER BY source_key;

-- ข้อมูลในตารางปลายทางแยกตามบริษัท/สถานะ
SELECT source_key, company_code, row_state, is_active, COUNT(*) AS n
FROM dbo.sap_target GROUP BY source_key, company_code, row_state, is_active;    -- non-SAP: dbo.non_sap_target

-- snapshot รายเดือน (ตัวอย่าง cycle 2026-11)
SELECT source_key, company_code, COUNT(*) AS n FROM dbo.SAP_202611 GROUP BY source_key, company_code;

-- ผลโหลดล่าสุดต่อ source+company (ใช้ได้ทั้ง SAP/NON_SAP)
SELECT * FROM ops.source_load_status ORDER BY source_key, company_code;
-- freshness flag (NEVER_LOADED/CLOSED/FAILING/STALE/OK) ทั้ง SAP และ NON_SAP (คอลัมน์ source_system)
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag, source_key;
```
helper (อ่านอย่างเดียว): `py scripts\_e2e_state.py <cycle>` สรุป registry/rule/การ์ด/ตารางปลายทาง/ตาราง snapshot/log ในครั้งเดียว ·
`py scripts\_e2e_verify.py snapshot|target|monthly <cycle>` เทียบ snapshot กับ `hr`, ปลายทางกับ snapshot, ตารางรายเดือนกับปลายทาง

---

## 9. ตั้งให้รันอัตโนมัติ (scheduler)

PowerShell แบบ Administrator ครั้งเดียว:
```powershell
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
```
ลงทะเบียน 4 งาน (และถอน `ApprovalEscalateAdminDaily` / `ApprovalScanLoadMonthly` ที่เลิกใช้ออกให้): `ApprovalSyncConfigDaily` 05:30 · `ApprovalExpireResendDaily` 06:00 · `ApprovalSendMonthly` วันที่ 25 06:30 ·
`ApprovalUnifiedMonthly` วันที่ 1 03:00 · log ที่ `scheduler\logs\` · ถอน: `... register_tasks.ps1 -Unregister`
`ApprovalSnapshotRetentionMonthly` (วันที่ 1 04:30) ปิดไว้ ลงทะเบียนเมื่อใส่ `-EnableSnapshotRetention` (และถอน `ApprovalRetentionDaily` เดิมที่ค้างอยู่ให้)
รายละเอียดและการรัน wrapper ด้วยมือ: `scheduler/README.md`

---

## 10. สคริปต์ใน `run/` (ตรวจก่อนใช้)

| สคริปต์ | สถานะ |
|---|---|
| `send.ps1` (ส่ง args ต่อให้ `send_card.py`; `-DryRun` = `--dry-run` แผนล้วน, `-NoSend` = `--no-send`) | ใช้ได้ (`callback.ps1` ย้ายไป `legacy_callback/`) |
| `unified.ps1` (`unified_load.py`) | ใช้ได้ |
| `scanlog.ps1`, `show-log.ps1`, `status.ps1` | ใช้ได้บางส่วน: บางตัวอ่าน `hr_position_target` / ตั้งต้นจาก `DEMO_`/`HR_POSITION` ให้ใช้ SQL หัวข้อ 8 แทน |
| `scan.ps1`, `snapshot.ps1` | **legacy** (`scan_load.py` / `snapshot.py` → `hr_position_target`) ไม่ใช่เส้นทางจริง |
| `_manual_resend.py` | ใช้ได้: ส่งการ์ด PENDING ใบใหม่ (`card_version+1`) เมื่อผู้รับไม่ได้รับการ์ด `py run\_manual_resend.py --cycle 2026-11 --request SAP_0250:0250 [--dry-run | --no-send]` (`--dry-run` = ดูแผนว่าจะ bump เป็น cv+1 ไม่เขียนอะไร; `--no-send` = bump + บันทึกการ์ดใหม่แต่ไม่ยิง PA) (ตัวอย่าง `HR_POSITION` ใน docstring ใช้ไม่ได้) |
| `demo.ps1`, `demo-merge.ps1`, `demo-unified.ps1` | **ใช้ไม่ได้/legacy**: อ้าง source `HR_POSITION` หรือ `DEMO_*` แบบ 7 คอลัมน์ (`HR_POSITION` ถูกเลิกใช้แล้ว) |

ลำดับทดสอบ และสคริปต์ที่ยังใช้ได้/ใช้ไม่ได้ทั้งหมด: `sandbox/TEST_LADDER.md`

---

## 11. รันเทสต์

```powershell
py tests\_run_all.py                                  # 11 ชุด regression (ต่อ Azure SQL จริง ใช้ key ของตัวเองและล้างตอนจบ)
py tests\test_expire_cutoff_unit.py                   # unit ไม่แตะ DB
py sandbox\_verify_wide_flow.py --shape non_sap       # WIDE end-to-end ของ non-SAP (29 checks)
py sandbox\_verify_wide_flow.py --shape sap           # SAP (29 checks)
py sandbox\_verify_excel_export.py                     # Excel (19 checks; ต้องมีการ์ด NON_SAP_UPPC/6590 ของรอบ 2026-11 ก่อน)
```
ห้ามรันหลายชุดพร้อมกัน หรือขณะ scheduler ทำงาน (บางชุดปิด `routing_rule.active` ชั่วคราว) รายละเอียด: `sandbox/TEST_LADDER.md`

---

## 12. ปัญหาที่เจอบ่อย

| อาการ | สาเหตุ / วิธีแก้ |
|---|---|
| แถวใน List ขึ้น `ไม่พบข้อมูลของบริษัท ... ใน hr` | ยังไม่มีข้อมูล/view ของบริษัทใน `hr`, พิมพ์รหัสผิด หรือเลือก System ผิด รอทีม data แล้ว sync ใหม่ |
| `Data Owner และ Admin ต้องเป็นคนละคน` | owner กับ admin เป็นอีเมลเดียวกัน (เทียบแบบไม่สนตัวพิมพ์) |
| `send_card` แจ้ง `มีการ์ดของ ... อยู่แล้ว ... ไม่เขียนทับ` | มีการ์ดของรอบนั้นแล้ว ทำตามคำแนะนำในข้อความ (`resubmit_card.py` สำหรับ REJECTED/EXPIRED) |
| `send_card` แจ้ง `ไม่พบ config` | บริษัทไม่มี `routing_rule` ที่ active หรือ source ไม่ active: ตรวจ List → sync |
| `send_monthly` ข้าม `ส่งการ์ดรอบนี้ไปแล้ว` ทั้งที่ยังไม่ได้ส่งจริง | เคยรัน `send_card --no-send` (หรือ `send_card --dry-run` ก่อนการแก้ที่ทำให้เป็นแผนล้วน) ซึ่งบันทึก PENDING ไว้ (ล้างด้วย `scripts\_undo_dry_run_card.py` หรือรอใบนั้นหมดอายุแล้ว `expire_and_resend` จะส่งใบใหม่ให้) |
| การ์ดไม่เข้า | `POWER_AUTOMATE_FLOW_URL` ผิด/flow ปิดอยู่; ดู `[WARN] ส่งการ์ดถึง ... ไม่สำเร็จ` ใน output; ผู้รับนอก tenant ต้องให้ flow รองรับ |
| ไม่มีปุ่ม View records | export Excel ล้ม (ดู `[WARN] export SharePoint ไม่สำเร็จ`) ตรวจ `SP_*` และสิทธิ์ Graph (`docs/sharepoint_export_setup.md`) |
| callback ตอบ `UNAUTHORIZED_RESPONDER` | ผู้กดไม่ใช่ owner/admin ใน `routing_rule` ปัจจุบัน (เปลี่ยน owner ใน List หลังส่งการ์ดทำให้เจ้าของเดิมกดไม่ได้) หรือ rule ไม่มี object id และไม่ได้เปิด UPN fallback |
| callback ตอบ `REJECTED_STAMP` | `NOT_PENDING` มีคนตัดสินแล้ว/หมดอายุแล้ว (ถ้าเป็นคนเดิม คำตัดสินเดิม และ card_version เดิมที่ถูกบันทึกไว้แล้ว callback ตอบ `COMPLETED` `note=already recorded` แทน) · `STALE_CARD` กดการ์ดใบเก่า (หลัง resend/resubmit) · `EXPIRED` เลยเวลา |
| `scan_unified` ผล `FAILED_NO_SNAPSHOT` / `FAILED_SNAPSHOT_INCOMPLETE` | การ์ดนี้ไม่มีภาพตอนส่ง/ภาพไม่ครบ ไม่มีทางกู้จากภาพเดิม การ์ดเป็น APPROVED จึงใช้ `resubmit_card.py` ไม่ได้ ต้องแก้ด้วยมือ (ดู `docs/unified_operations_guide.md`) |
| `FAILED_DELETE_THRESHOLD` | ข้อมูลหายเกินเกณฑ์ (มากกว่า 10 แถว **และ** เกิน 20%) ตรวจว่า `hr` ส่งข้อมูลครบจริงก่อน ไม่ใช่เร่งข้ามเกณฑ์ |
| `REJECTED_OLDER_CYCLE` | มีรอบใหม่กว่าโหลดไปแล้ว (cycle guard) การ์ดรอบเก่าไม่เข้า — เป็นสถานะสุดท้าย: `load_status = SKIPPED_OLDER_CYCLE` ไม่นับ fail ไม่บล็อก snapshot ไม่ถูกหยิบซ้ำ ไม่ต้องทำอะไร เว้นแต่ข้อมูลรอบเก่านั้นต้องถูกโหลดจริง |
| `SNAPSHOT_BLOCKED` (exit 2) | มีบริษัท active ที่ยังไม่ครบ ดูรายชื่อกลุ่ม A/B/C; กลุ่ม A แสดงสถานะการ์ดในวงเล็บ: `REJECTED`/`EXPIRED` = ส่งใหม่ด้วย `resubmit_card.py` (หัวข้อ 4.1) แล้วรัน `scan_unified` รอบเดิมซ้ำ, `PENDING`/`NO_CARD` = รอ owner; หรือยืนยันข้ามด้วย `--force` |
| `SNAPSHOT_SKIPPED ... มีอยู่แล้ว` | ตารางรายเดือนมีอยู่แล้ว (กันทับภาพสิ้นเดือน) ใช้ `--overwrite` เมื่อมั่นใจ |
| งานรายเดือนไม่ merge อะไรเลย | cycle ผิดเดือน: `scan_unified --cycle` ต้องเป็นเดือนที่ส่งการ์ด ตรวจ `approval_status.cycle_id` |
| ต่อ DB ไม่ได้ / timeout | firewall Azure SQL ไม่เปิด IP เครื่อง |
| `OpenSSL library could not be loaded` (macOS) | `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` (ลง `brew install openssl@3` ถ้ายังไม่มี) |
| ยิง PA แล้ว `CERTIFICATE_VERIFY_FAILED` | อยู่หลัง proxy/SSL inspection ต้องมี `truststore` (`pip install truststore`) |
| รัน .ps1 ไม่ได้ (scripts disabled) | `Set-ExecutionPolicy -Scope Process -Bypass -Force` ก่อน |

แก้ปัญหา merge/snapshot เชิงลึก: `docs/unified_operations_guide.md`
