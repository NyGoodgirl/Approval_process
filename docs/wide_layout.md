# โครงสร้างแบบ WIDE — ตารางปลายทางที่ mirror จาก `hr` ทุกคอลัมน์

เอกสารนี้อธิบายโครงสร้างที่ใช้จริงตอนนี้ (แทนแนวคิด "คอลัมน์มาตรฐาน 7 ตัว + attributes_json" ในเอกสารเก่า)

## 1. ทำไมเปลี่ยน

ข้อมูลใน `datatank_thai.hr` มีโครงสร้างแค่ 2 แบบ และกว้างมาก

| กลุ่ม | ตารางต้นทาง | คอลัมน์ในตาราง | คอลัมน์ข้อมูลที่เก็บ |
|---|---|---|---|
| non-SAP | `non_sap_<source>` (เช่น `non_sap_uppc`) | 72 | 69 |
| SAP | `sap_<company>` (เช่น `sap_0740`) | 315 | 312 |

(ตัดออก 3 คอลัมน์: `company_code` ซึ่งเป็น key แยกต่างหาก, `_log_id`, `_load_at` ซึ่งเป็นข้อมูลการโหลดที่เปลี่ยนทุกครั้ง)

แนวคิดเดิมยัดทุกอย่างลง 7 คอลัมน์ + JSON ทำให้ค้นเป็นคอลัมน์ไม่ได้และต้องมี view แปลงต่อ source
แบบ WIDE ให้ snapshot และตารางปลายทางมีคอลัมน์เหมือน `hr` ตรงๆ จึงไม่ต้องมี view แปลง

## 2. ตารางที่ใช้

| ตาราง | หน้าที่ |
|---|---|
| `dbo.non_sap_target` | ปลายทางของ non-SAP ทุก source (SCD type 2) |
| `dbo.sap_target` | ปลายทางของ SAP ทุกบริษัท (SCD type 2) |
| `approval.approval_snapshot_non_sap` | ภาพข้อมูลตอนส่งการ์ด (non-SAP) ผูก `approval_snapshot_header` |
| `approval.approval_snapshot_sap` | ภาพข้อมูลตอนส่งการ์ด (SAP) |
| `approval.approval_snapshot_header` | 1 แถวต่อ (cycle, source, company, `card_version`): `row_count`, `captured_at` — merge ใช้ตรวจว่าภาพครบ |
| `dbo.NON_SAP_<yyyyMM>`, `dbo.SAP_<yyyyMM>` | snapshot รายเดือน: สำเนาของ **ทุกแถว `is_active=1` ของทั้งตาราง** target (ทุก source/บริษัท รวมแถว DELETED ที่ยัง active) + `snapshot_cycle`, `snapshot_taken_at` ไม่มี `row_sk` |
| `dbo.non_sap_target_old7`, `dbo.sap_target_old7` | ตารางเดิมแบบ 7 คอลัมน์ (legacy) เก็บไว้ให้เทสต์เดิม ดูหัวข้อ 8 |

คอลัมน์ในตารางปลายทาง
- **key:** `source_key`, `company_code`, `business_key` (ค่าจาก `source_registry.id_col` เช่น `scg_employee_id` / `personnel_number`)
- **ข้อมูล:** คอลัมน์ของ `hr` ทั้งหมดยกเว้นที่ตัดออก ชื่อและชนิดเหมือนต้นฉบับ (`NVARCHAR(4000)` และ `DATE`)
- **ควบคุม:** `row_sk` (id ใหม่ทุกเวอร์ชัน), `row_hash`, `valid_from`, `valid_to`, `is_active`, `row_state` (ACTIVE/DELETED),
  `source_system`, `cycle_id`, `request_id`, `load_batch_key`, `loaded_at`, `source_as_of`, `deleted_at` (16 คอลัมน์รวม key)
  → `non_sap_target` = 69 + 16 = 85 คอลัมน์, `sap_target` = 312 + 16 = 328; ตาราง snapshot ตอนส่งการ์ด = ข้อมูล + 8 คอลัมน์ควบคุม
  (`snapshot_id, snapshot_header_id, cycle_id, source_key, company_code, card_version, business_key, source_as_of`) = 77 / 320 คอลัมน์
- กฎ: 1 (`source_key`, `company_code`, `business_key`) มีเวอร์ชัน active ได้แถวเดียว (unique index `UQ_<target>_active` แบบกรอง `is_active=1`);
  ตาราง snapshot มี unique (`snapshot_header_id`, `business_key`) → view ที่มี `business_key` ซ้ำในบริษัทเดียวทำให้ clone ล้ม
- `valid_from`/`valid_to` คือเวลา job รันจริง (ICT) ไม่ใช่วันที่ 1 ของรอบ

ชื่อตารางกำหนดที่เดียวใน `src/wide_layout.py` (`TABLES`)

## 3. 1 ตารางใน `hr` = 1 source

- non-SAP: 1 ตาราง = 1 source เช่น `NON_SAP_UPPC` ← `hr.v_non_sap_uppc`
- SAP: ข้อมูลแยก 1 ตารางต่อบริษัท จึงลงทะเบียนเป็น 1 source ต่อบริษัท เช่น `SAP_0740` ← `hr.v_sap_0740`
  (ทั้งหมดยังไปลง `dbo.sap_target` ตารางเดียว)
- view `hr.v_*` คือ view "load ล่าสุด" (แถวที่ `_load_at` เป็นค่า MAX) ที่ทีมโหลด HR สร้างให้ ตาราง `hr.non_sap_*` / `hr.sap_*` ต้นทางมี `company_code`, `_log_id`, `_load_at` เพิ่มจากคอลัมน์ข้อมูล
- ช่อง `source_registry.src_view` ชี้ view `hr.v_*` ตรงๆ และ `id_col` = คอลัมน์ business key
  (`scg_employee_id` / `personnel_number`) คอลัมน์ `source_registry.layout = 'WIDE'` บอกให้ระบบใช้เส้นทางนี้
  (ค่าเริ่มต้น `CANONICAL` = แบบเดิม; source ที่ลงทะเบียนอัตโนมัติ/ด้วย `register_wide_source.py` เป็น `WIDE` เสมอ)

## 4. Flow

```
SharePoint List ──sync──► routing_rule (ผู้อนุมัติต่อบริษัท)
                                   │
วันที่ 25  send_monthly → send_card ──► อ่าน hr.v_* ของบริษัทนั้น ──► approval_snapshot_<non_sap|sap> (ภาพที่ผู้อนุมัติเห็น)
                                   └──► การ์ด (จำนวนแถว + ปุ่ม View = ไฟล์ Excel จาก snapshot) ถึง owner และ admin พร้อมกัน
ผู้อนุมัติกด ──► PA เขียน item ลง List ApprovalLog ──► callback_app (ทุก 30 นาที) อ่านแล้วบันทึก approval_status = APPROVED / REJECTED
วันที่ 1 ของเดือนถัดไป   scan_unified --cycle <รอบของการ์ด> ──► merge จาก snapshot (cv ที่ถูก APPROVE) เข้า dbo.non_sap_target / dbo.sap_target
                          ──► ปิดบริษัทที่ถึงรอบ ──► snapshot รายเดือน NON_SAP_<yyyyMM> / SAP_<yyyyMM>
```

merge อ่านจาก snapshot เสมอ ไม่อ่าน `hr` สด ข้อมูลที่เปลี่ยนใน `hr` หลังส่งการ์ดจึงไม่เข้ารอบนั้น

การ merge ต่อ (source, บริษัท) ใน transaction เดียว ทุกคำสั่งกรองด้วย `source_key` + `company_code`
1. ปิดเวอร์ชันที่ `row_hash` เปลี่ยน (หรือแถวที่เคยถูกมาร์ค DELETED)
2. insert เวอร์ชันใหม่ของแถวใหม่/แถวที่เปลี่ยน
3. แถวที่หายจาก snapshot: ปิดของเดิมแล้วเพิ่มแถว DELETED

guard ก่อนเริ่ม (ผลที่ล้มไม่แตะ target): cycle เก่ากว่า `last_cycle_id`, ไม่มี header/จำนวนแถวไม่ตรง `row_count`, key เป็น NULL หรือซ้ำ, ลบเกินเกณฑ์
(> `SCAN_DELETE_MIN` แถว (default 10) **และ** > `SCAN_DELETE_PCT` (default 20%) ของแถว active) — รายละเอียดใน `docs/design_scan_load.md`

`row_hash` คำนวณจากคอลัมน์ข้อมูลทั้งหมดตามลำดับ แบ่งเป็นก้อนละ 100 คอลัมน์ (`CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์)
แต่ละก้อนขึ้นต้นด้วย `CONVERT(NVARCHAR(MAX), N'')` กันตัดที่ 4000 ตัวอักษร ค่า NULL แทนด้วย `<NULL>` คั่นด้วย `NCHAR(31)`

## 5. เพิ่ม source ใหม่

### 5.1 ปกติ: ไม่ต้องทำเอง (user ใส่แค่บริษัทใน SharePoint List)

List ไม่มีช่อง Source user ใส่แค่ Company, System (SAP / NON_SAP), CompanyName และอีเมล Owner (กับ Admin ถ้ามี)
งาน sync (รายวัน 05:30) จะ
1. หา source ที่ถือบริษัทนั้น โดยอ่านค่า `company_code` ที่มีจริงใน view ของ `hr` ที่ชื่อตามแบบแผน (`src/source_discovery.py`)
   - `hr.v_sap_<บริษัท>` เป็น source `SAP_<บริษัท>` คีย์ `personnel_number`
   - `hr.v_non_sap_<ชื่อ>` เป็น source `NON_SAP_<ชื่อ>` คีย์ `scg_employee_id`
   - object อื่นใน `hr` (demo, `sap_no_company`, test view) ไม่ถูกเลือกเด็ดขาด user ระบุได้แค่รหัสบริษัท ไม่ใช่ชื่อตาราง
2. ลงทะเบียน source ให้ถ้ายังไม่มี หลังตรวจว่า view ตรงกับตาราง snapshot/target (`src/source_registration.py`)
   ลงทะเบียนเฉพาะ source ที่แถวที่ผ่านการตรวจแล้วใช้จริง
3. สร้าง rule ของ (source, บริษัท) และเขียนผลกลับที่ช่อง Sync Message เช่น `synced; Source=SAP_0750`

ปฏิเสธแถว (ไม่แตะ rule) พร้อมเหตุผลใน Sync Message เมื่อ: ไม่พบข้อมูลบริษัทใน `hr` (พิมพ์ผิด/เลือก System ผิด/ข้อมูลยังไม่เข้า),
บริษัทพบในหลาย source (ดีไซน์ไม่ให้เกิด ต้องแก้ข้อมูลใน `hr`), คอลัมน์ของ view ไม่ตรงกับตาราง, หรือ source นั้นถูกปิดไว้ใน registry (`active = 0`)
(ข้อความและกฎครบ ดู `docs/sharepoint_config_list_setup.md` หัวข้อ 6)
ปิดการลงทะเบียนอัตโนมัติได้ด้วย `py src/sync_routing_from_sharepoint.py --no-auto-register`

### 5.2 ลงทะเบียนมือ (view ที่ชื่อไม่ตรงแบบแผน หรือใช้คีย์อื่น)

ต้องมีตาราง/view ใน `hr` ที่โครงสร้างตรงกับกลุ่มของมัน (non-SAP 72 คอลัมน์ / SAP 315 คอลัมน์)

```
# 1) ลงทะเบียน source (ตรวจก่อนว่า view ตรงกับตาราง snapshot/target ถ้าไม่ตรงจะหยุดและบอกคอลัมน์ที่ต่าง)
py scripts/register_wide_source.py --source-key NON_SAP_XXXX --system NON_SAP --view hr.v_non_sap_xxxx --id-col scg_employee_id --dry-run
py scripts/register_wide_source.py --source-key NON_SAP_XXXX --system NON_SAP --view hr.v_non_sap_xxxx --id-col scg_employee_id
#    SAP ทุกบริษัทพร้อมกัน: py scripts/register_sap_companies.py

# 2) เพิ่มแถวผู้อนุมัติใน SharePoint List
py scripts/sp_add_company_row.py --company 6590 --owner someone@example.com --dry-run

# 3) sync เข้า routing_rule
py src/sync_routing_from_sharepoint.py --dry-run
py src/sync_routing_from_sharepoint.py
```

ปิด/เปิดผู้อนุมัติของบริษัท: `py scripts/sp_set_active.py --company C --no|--yes` แล้ว sync อีกครั้ง

## 6. เมื่อ `hr` เพิ่มหรือลบคอลัมน์

ระบบหยุดและแจ้งก่อนเขียนข้อมูลผิด ข้อความที่จะเจอ
- ตอนส่งการ์ด: `<view> ไม่ตรงกับตาราง snapshot (ขาดคอลัมน์: ...; มีคอลัมน์เกินที่ snapshot ไม่มี: ...)`
- ตอน merge: `<ตาราง target> ไม่ตรงกับตาราง snapshot (...)`

วิธีแก้: เพิ่มคอลัมน์ใน **ทั้งตาราง snapshot และตาราง target ของระบบนั้น** ให้ชื่อและชนิดเหมือน `hr` (ให้เป็น NULL ได้)

```sql
ALTER TABLE approval.approval_snapshot_non_sap ADD [new_column] NVARCHAR(4000) NULL;
ALTER TABLE dbo.non_sap_target                 ADD [new_column] NVARCHAR(4000) NULL;
```

ข้อควรรู้: `row_hash` นับคอลัมน์ใหม่ด้วย ดังนั้นหลังเพิ่มคอลัมน์ **ทุกแถวจะถูกมองว่าเปลี่ยน** ในการ merge ครั้งถัดไป
(ได้เวอร์ชันใหม่ของทุกคน 1 ครั้ง) ควรทำช่วงที่ยอมรับได้ และตรวจ `scan_load_log` หลังรอบนั้น
`scripts/gen_wide_ddl.py` สร้างเฉพาะ `CREATE TABLE` สำหรับ DB ใหม่ ไม่ได้สร้าง `ALTER`

## 7. ไฟล์ Excel ปุ่ม View

ซ่อนคอลัมน์อ่อนไหวเป็นค่าเริ่มต้น (เลขบัตร เลขภาษี บัญชีธนาคาร เงินเดือน) ปรับได้ด้วย `EXPORT_HIDE_COLUMNS`
ดู `docs/sharepoint_export_setup.md` ตารางปลายทางยังเก็บคอลัมน์เหล่านี้ครบ **ยังไม่ได้ตั้งสิทธิ์/masking ที่ตารางปลายทาง** (เลื่อนไว้)

## 8. ตารางเดิมแบบ 7 คอลัมน์ (legacy)

เส้นทาง `CANONICAL` ยังอยู่ในโค้ดเพื่อให้เทสต์เดิมใช้ต่อได้ แต่ไม่มี source ใดใช้แล้ว
- ตารางเดิมถูกเปลี่ยนชื่อเป็น `dbo.non_sap_target_old7`, `dbo.sap_target_old7` (ตั้งชื่อใน `src/target_systems.py`)
- `HR_POSITION` (source ทดสอบเก่า) ถูกเลิกใช้: `source_registry.active = 0`, rule ปิดทั้งหมด, ไม่มีแถวใน `dbo.non_sap_target`/`sap_target`
  (ประวัติการ์ด/snapshot เก่าใน `approval_status`/`approval_snapshot*` ยังอยู่จนกว่า retention จะลบ) — คำสั่งที่ใช้ `--source-key HR_POSITION` ใช้ไม่ได้อีก (`send_card` จะหยุดด้วย "ไม่พบ config")
- ถ้า source แบบ CANONICAL ที่ active ปนกับ WIDE ในระบบเดียวกัน snapshot รายเดือนจะถูก BLOCKED (ไม่ข้ามแถวเงียบๆ)

## 9. สคริปต์ที่เกี่ยวข้อง

| สคริปต์ | ใช้ทำอะไร |
|---|---|
| `scripts/gen_wide_ddl.py` | สร้างไฟล์ `sql/wide_<shape>.sql` จากโครงสร้างของ `hr` (ไม่รันบน DB) |
| `scripts/register_wide_source.py`, `register_sap_companies.py` | ลงทะเบียน source (ตรวจก่อน มี `--dry-run`) |
| `scripts/sp_add_company_row.py`, `sp_set_active.py`, `sp_set_admin.py`, `sp_delete_row.py` | เพิ่ม / เปิด-ปิด / ตั้ง admin / ลบแถวใน SharePoint List (ลบได้เฉพาะแถวที่ปิดอยู่) |
| `scripts/sp_seed_companies.py` | ใส่ทุกบริษัทจาก `data/Companycode-name.xlsx` ลง List เป็นแถวปิด (ข้ามบริษัทที่มีแถวแล้ว) |
| `src/source_discovery.py`, `src/source_registration.py` | หา source จากบริษัท / ตรวจและลงทะเบียน source (ใช้ใน sync) |
| `scripts/unregister_unused_source.py` | ถอนการลงทะเบียน source ที่ยังไม่มีอะไรอ้างอิง (ปฏิเสธถ้ามี rule/การ์ด/ข้อมูล) |
| `scripts/expire_pending_of_source.py` | มาร์คการ์ด PENDING ของ source หนึ่งเป็น EXPIRED โดยไม่ resend (ใช้ตอนเลิกใช้ source) |
| `scripts/cutover_wide_tables.py` | สลับชื่อตารางเป็นชื่อสุดท้าย (ทำไปแล้ว มี `--rollback`) |
| `scripts/rename_v2_constraints.py` | เอาคำลงท้าย `_v2` ออกจากชื่อ constraint/index (ทำไปแล้ว) |
| `scripts/set_source_active.py` | เปิด/ปิด `source_registry.active` ของ source (ปฏิเสธการปิดถ้ายังมี rule active) |
| `scripts/_undo_dry_run_card.py` | ลบแถว PENDING + snapshot ที่ `send_card --no-send` (หรือ `--dry-run` รุ่นเก่า) ทิ้งไว้ (เฉพาะการ์ดที่ไม่เคยถูกส่ง) |
| `sql/migrate_registry_layout.sql` | เพิ่มคอลัมน์ `source_registry.layout` |
| `sql/wide_non_sap.sql`, `sql/wide_sap.sql` | สร้างตาราง WIDE บน DB ใหม่ (รันซ้ำได้ ไม่สร้างของที่มีอยู่) |

ติดตั้งบน DB ใหม่: `schema.sql` และไฟล์ในลำดับของ README ก่อน แล้วจึง `migrate_registry_layout.sql`, `wide_non_sap.sql`, `wide_sap.sql`

## 10. เทสต์

```
py tests/_run_all.py                         # 11 ชุด: เทสต์เดิม 10 ชุด (เส้นทาง CANONICAL, ใช้ตาราง *_old7) + test_source_discovery
py tests/test_expire_cutoff_unit.py          # เทสต์เดิมที่ _run_all ไม่รวม (เช่นเดียวกับ tests/smoke_schema.py)
py tests/test_source_discovery.py            # หา source จากบริษัท + ลงทะเบียนอัตโนมัติ (อ่านอย่างเดียว ไม่เขียน DB)
py sandbox/_verify_wide_flow.py --shape non_sap   # clone → merge → เปลี่ยน/ลบ → snapshot รายเดือน → ล้างข้อมูลเก่า
py sandbox/_verify_wide_flow.py --shape sap
py sandbox/_verify_excel_export.py           # ไฟล์ Excel (ในหน่วยความจำ ไม่อัปโหลด)
```

เทสต์ WIDE (`_verify_wide_flow.py`, 29 checks ต่อ shape) สร้าง source ทดสอบชื่อ `__WIDE_TEST_*` ของตัวเอง ใช้ cycle `2096-01`/`2096-02`/`2096-03` เขียนแถวทดสอบลงตาราง WIDE จริง
และสร้าง/ลบตาราง `dbo.NON_SAP_209602` / `dbo.SAP_209602` ล้างทุกอย่างตอนจบ (รวมกรณีล้ม) ไม่เขียน/แก้ rule หรือการ์ดของ source จริง (ยกเว้นผลข้างเคียงของขั้นปิดบริษัทตามข้อควรระวังด้านล่าง)
snapshot รายเดือนที่ทดสอบจะอ่านทุกแถว `is_active=1` ของตารางจริงเพื่อคัดลอก

ข้อควรระวังของ `_verify_wide_flow.py`: ขั้นทดสอบการปิดบริษัทเรียก `run_closures("2096-03", system=<ระบบของ shape>)` ซึ่งหยิบ **ทุก** rule ที่ active และมี `closed_from_cycle <= 2096-03` ที่ยังไม่ `CLOSED`
(ไม่ใช่แค่ source ทดสอบ) จึงไม่ควรรันขณะที่มี rule จริงตั้ง `closed_from_cycle` ไว้แต่ยังไม่ถูกปิด. ขั้น monthly snapshot ใช้ `force=True` (ข้าม guard ความครบ) และตอนเริ่ม/จบสคริปต์ลบตาราง `dbo.NON_SAP_209602`/`SAP_209602` ที่ค้างจากรอบก่อนให้

เทสต์เดิม (CANONICAL) บางชุดปิด `routing_rule` ที่ active ของ source อื่นชั่วคราวแล้วเปิดคืนตอนจบ — อย่ารันพร้อมงาน scheduler; ถ้าเทสต์ค้างกลางทาง
ตรวจ/คืนค่าด้วย `scripts/_rule_state.py save|diff|restore` ลำดับและข้อควรระวังทั้งหมด ดู `sandbox/TEST_LADDER.md`

## 11. เพิ่มและลดบริษัท (source คงที่ บริษัทเปลี่ยน)

### เพิ่มบริษัท

ทั้งสองกรณีด้านล่าง user ทำแค่ใน SharePoint List (ดูหัวข้อ 5.1) ส่วนที่ต่างกันคือข้อมูลต้องมาถึง `hr` ก่อน

**กรณี A: ข้อมูลของบริษัทอยู่ในตารางของ source ที่ลงทะเบียนแล้ว** (เป็นค่า `company_code` ใหม่) ทำแค่ใน SharePoint List
1. ให้ทีมโหลด HR ส่งข้อมูลของบริษัทเข้าตารางของ source นั้นก่อน (sync จะปฏิเสธบริษัทที่ยังไม่มีข้อมูล)
2. เพิ่มแถวใน `Approver Config`: Company, CompanyName, System, DataOwnerEmail (AdminEmail ถ้ามี), Active
   ไม่มีช่อง Source ระบบหาจาก Company ให้ (ตั้ง `Active = No` ไว้ก่อนถ้ายังไม่พร้อมส่งการ์ด)
3. รอ sync รายวัน (05:30) หรือรัน `py src/sync_routing_from_sharepoint.py` ดูผลที่คอลัมน์ `SyncStatus` / `SyncMessage` ของแถว
4. วันที่ 25 `send_monthly` ส่งการ์ดให้เอง ถ้าเพิ่มหลังวันที่ 25 ให้รัน `py src/send_monthly.py` อีกครั้ง
   (รันซ้ำปลอดภัย: ข้ามบริษัทที่มีการ์ดของรอบนั้นแล้ว)

**กรณี B: บริษัทมาเป็นตาราง/view ใหม่ใน `hr`** (ที่ผ่านมา SAP แยก 1 ตารางต่อบริษัท เช่น `hr.v_sap_0750`)
ถ้า view ชื่อตามแบบแผน (`hr.v_sap_<บริษัท>` / `hr.v_non_sap_<ชื่อ>`) sync ลงทะเบียน source ให้เอง ทำตามกรณี A ได้เลย
ลงทะเบียนมือเฉพาะ view ที่ชื่อไม่ตรงแบบแผนหรือใช้คีย์อื่น (หัวข้อ 5.2) เช่น
```
py scripts/register_wide_source.py --source-key SAP_0999 --system SAP --view hr.v_sap_0999 --id-col personnel_number --dry-run
py scripts/register_wide_source.py --source-key SAP_0999 --system SAP --view hr.v_sap_0999 --id-col personnel_number
py scripts/sp_add_company_row.py --company 0999 --owner owner@example.com   # เพิ่มแถวใน List
```

### ลดบริษัท (เลิกส่งการ์ด)
ลบแถวใน List **ไม่** ปิดสิทธิ์ให้ (กันลบพลาด) ให้ตั้ง `Active = No` แทน

| ต้องการ | ทำอย่างไร | ผลกับข้อมูลใน target |
|---|---|---|
| หยุดส่งการ์ดบริษัทนี้ | `Active = No` ใน List แล้ว sync (`py scripts/sp_set_active.py --company C --no`) | ไม่เปลี่ยน แถวเดิมยังเป็น ACTIVE |
| ปิดบริษัทจริง (ข้อมูลใน target ถูกมาร์ค DELETED พร้อมประวัติ) | ตั้ง `closed_from_cycle` (ดูด้านล่าง) | ทุกแถว ACTIVE ถูกปิดและเพิ่มแถว DELETED ประวัติเก่ายังอยู่ |

ปิดบริษัทจริงทำเป็นลำดับนี้ (ไม่มีช่องใน List ต้องรัน SQL เอง และ **งานปิดจะทำเฉพาะ rule ที่ยัง active อยู่**
จึงห้ามตั้ง `Active = No` ก่อนงานปิดรัน):
1. ตั้งรอบแรกที่ถือว่าปิดแล้ว (รูปแบบ `YYYY-MM`) ขณะที่ rule ยัง active
   ```sql
   UPDATE approval.routing_rule SET closed_from_cycle = '2027-01'
   WHERE source_key = 'SAP_0999' AND routing_value = '0999';
   ```
2. `scan_unified` ของรอบนั้น (หรือ `py src/unified_load.py --closures --cycle 2027-01`) มาร์คทุกแถวเป็น DELETED และบันทึกผล `CLOSED`
   (ข้าม guard ลบจำนวนมากเพราะตั้งใจลบทั้งบริษัท) และตั้งแต่รอบนั้น `send_monthly` ข้ามบริษัทนี้
3. หลังผล `CLOSED` แล้วจึงตั้ง `Active = No` ใน List เพื่อเก็บให้เรียบร้อย

ข้อควรระวัง
- ถ้าบริษัทมีการ์ด PENDING ค้างตอนปิด rule งาน `expire_and_resend` จะมาร์คเป็น EXPIRED และบันทึก error 1 ครั้งต่อใบ
  (ไม่ส่งการ์ดจริง) ปิดก่อนได้ด้วย `py scripts/expire_pending_of_source.py --source-key S` แต่สคริปต์นี้ทำทั้ง source
  ถ้า source มีหลายบริษัทจะปิดการ์ดของบริษัทอื่นด้วย
- ทดสอบการปิดบริษัทแบบ WIDE ใน `sandbox/_verify_wide_flow.py` (ข้อ 7: ปิดแล้วไม่เหลือ ACTIVE, ปิดซ้ำไม่ทำอะไร, `send_monthly` ข้าม)
