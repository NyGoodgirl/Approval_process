# Design: Snapshot ตอนส่งการ์ด — ผู้อนุมัติเห็นชุดไหน merge ชุดนั้น

สถานะ: IMPLEMENTED (layout WIDE) · อัปเดตให้ตรงโค้ดปัจจุบัน
โค้ดหลัก: `src/snapshot_source.py` (clone), `src/send_card.py` (เรียก clone), `src/sharepoint_export.py` (Excel), `src/unified_load.py` (merge)
SQL: `sql/approval_snapshot.sql` (header), `sql/wide_non_sap.sql`, `sql/wide_sap.sql` (ตาราง snapshot รายระบบ)
เอกสารเกี่ยวข้อง: `wide_layout.md` (โครงสร้าง WIDE), `unified_operations_guide.md` (merge/snapshot รายเดือน), `log_logic_detail.md`

---

## 0. โจทย์

```
10:00  hr: ABC Company, credit_limit = 1,000,000   (v1)
10:05  ส่ง Approval  → ต้องการให้ผู้อนุมัติตรวจ v1
10:10  ทีม HR โหลดข้อมูลใหม่: credit_limit = 2,000,000   (v2)
10:15  ผู้อนุมัติเปิดการ์ด
```

ถ้าทุกอย่างอ่าน `hr` สด ผู้อนุมัติจะเห็น v2 ทั้งที่ระบบส่ง v1 และตอน merge วันที่ 1 จะโหลดชุดที่ไม่มีใครอนุมัติ

**หลักการ:** ผู้อนุมัติเห็นชุดไหน ตอน Approve ต้อง merge ชุดนั้นเป๊ะ
ข้อมูลที่อนุมัติ immutable ตั้งแต่ตอนส่งการ์ดจนถึง merge เข้า target

---

## 1. หลักการออกแบบ

### 1.1 Snapshot = ภาพเต็มของ (source, company) ณ เวลาส่งการ์ด

snapshot เก็บ **ทุกแถวของบริษัทนั้นใน view ของ source** (`WHERE company_code = <บริษัท>`) ไม่ใช่เฉพาะแถวที่เปลี่ยน
เหตุผล: merge ทำ delete detection (แถว ACTIVE ใน target ที่ไม่อยู่ใน snapshot จะถูกมาร์ค DELETED)
ถ้า snapshot เก็บแค่ subset แถวที่ไม่ได้อยู่ในภาพจะถูกมาร์ค DELETED ผิด

### 1.2 อ่านจาก view ที่ `source_registry.src_view` ชี้

`src_view` ของ source แบบ WIDE ชี้ view "load ล่าสุด" ใน schema `hr` เช่น `hr.v_sap_0250`, `hr.v_non_sap_uppc`
(แถวที่ `_load_at` = MAX ของตาราง) ไม่มี view แปลงคอลัมน์ ตาราง snapshot มีคอลัมน์ชื่อและชนิดเหมือน `hr` ตรงๆ

### 1.3 Immutable ต่อ (cycle, source, company, card_version)

1 ภาพ = 1 `(cycle_id, source_key, company_code, card_version)` เขียนครั้งเดียว ไม่แก้ภายหลัง
resend / resubmit (card_version +1) เขียนภาพใหม่ของ version ใหม่ ภาพเก่าคงไว้
merge หยิบภาพของ `card_version` ที่ถูก APPROVED เท่านั้น

### 1.4 Snapshot คือ source-of-truth ของ merge

หลังส่งการ์ด `hr` เปลี่ยนอย่างไร (แก้ค่า เพิ่ม ลบแถว) merge ไม่เห็น ยกเว้นเมื่อมีการส่งการ์ดใหม่ (resend) ซึ่งถ่ายภาพใหม่

---

## 2. ตารางที่ใช้

| ตาราง | หน้าที่ |
|---|---|
| `approval.approval_snapshot_header` | 1 แถวต่อ scope (ใช้ร่วมทั้ง NON_SAP และ SAP) |
| `approval.approval_snapshot_non_sap` | แถวข้อมูลของ source ระบบ NON_SAP (key + 69 คอลัมน์ข้อมูลจาก `hr`) |
| `approval.approval_snapshot_sap` | แถวข้อมูลของ source ระบบ SAP (key + 312 คอลัมน์ข้อมูลจาก `hr`) |
| `approval.approval_snapshot` | **legacy (CANONICAL, only used by old tests)** แถวแบบ 7 คอลัมน์ + `attributes_json` ไม่มี source active ใช้ |

ชื่อตารางกำหนดที่เดียวใน `src/wide_layout.py` (`TABLES`) ตารางที่ใช้เลือกจาก `source_registry.layout` (`WIDE` = เส้นทางที่ใช้จริง) และระบบของบริษัท (`routing_rule.source_system` ถ้าไม่ตั้งใช้ `source_registry.source_system`)

### 2.1 `approval_snapshot_header`

| คอลัมน์ | ความหมาย |
|---|---|
| `snapshot_header_id` | PK (IDENTITY) |
| `cycle_id` CHAR(7) | `YYYY-MM` (CHECK รูปแบบ + เดือน 01-12) |
| `source_key`, `company_code` | NVARCHAR, collation `Latin1_General_100_CS_AS`, CHECK ไม่มี space ท้าย |
| `card_version` | INT >= 1 |
| `request_id` | `source_key:routing_value` |
| `row_count` | จำนวนแถวในภาพ (>= 0) `0` = ภาพว่างจริง |
| `captured_at` | เวลาถ่าย (เวลาไทย ICT, default ตอน INSERT) |

constraint สำคัญ: `UQ_snaph_scope UNIQUE (cycle_id, source_key, company_code, card_version)` กัน clone ซ้ำที่ชั้น DB

### 2.2 `approval_snapshot_non_sap` / `approval_snapshot_sap`

| กลุ่ม | คอลัมน์ |
|---|---|
| ควบคุม | `snapshot_id` (PK), `snapshot_header_id` (FK → header), `cycle_id`, `source_key`, `company_code`, `card_version`, `business_key`, `source_as_of` |
| ข้อมูล | คอลัมน์ของ `hr` ทั้งหมดยกเว้น `company_code`, `_log_id`, `_load_at` (NON_SAP 69 คอลัมน์ / SAP 312 คอลัมน์; `NVARCHAR(4000)` และ `DATE`) |

- `UNIQUE (snapshot_header_id, business_key)` (`UQ_approval_snapshot_non_sap_bk` / `UQ_approval_snapshot_sap_bk`): 1 business key ต่อ 1 ภาพ
- `business_key` = ค่าคอลัมน์ `source_registry.id_col` (NON_SAP `scg_employee_id`, SAP `personnel_number`) หลัง `LTRIM(RTRIM())` และ `CAST` เป็น `NVARCHAR(128)`
- `source_as_of` = `_load_at` ของแถวใน `hr` (CAST เป็น `DATETIME2(3)`)
- key columns ซ้ำกับ header เพื่อให้ merge query ด้วย `(source_key, company_code, cycle_id, card_version)` ได้โดยไม่ต้อง join header
- ไม่มี FK ไป `source_registry` (snapshot เป็นภาพ ณ อดีต) FK มีแค่ rows → header

### 2.3 ทำไมต้องมี header แยก

ภาพว่าง (บริษัทไม่มีแถวใน `hr` ตอนส่ง) กับ "ไม่เคยถ่ายภาพ" เป็น 0 แถวเหมือนกันในตาราง rows ส่วน header แยกสองกรณีได้

| กรณี | header | merge ทำอะไร |
|---|---|---|
| ถ่ายแล้ว ว่างจริง | มี, `row_count = 0` | `SKIPPED_EMPTY_SOURCE` (target ไม่ถูกแตะ) |
| ไม่เคยถ่าย (ส่งการ์ดก่อนมี snapshot / clone ล้ม) | ไม่มี | `FAILED_NO_SNAPSHOT` (ไม่ fallback ไปอ่าน `hr` สด) |
| ถ่ายแล้วแต่แถวไม่ครบ | มี, `row_count` ≠ จำนวนแถวจริง | `FAILED_SNAPSHOT_INCOMPLETE` |

header ยังเป็น anchor ของ retention (`captured_at`) และเป็นตัวกัน clone ซ้ำ (`UQ_snaph_scope`)

---

## 3. clone_on_send (`src/snapshot_source.py`)

`clone_on_send(source_key, company, cycle, request_id, card_version)` ทำตามลำดับ

```
1. autocommit=True: ตรวจ cycle (YYYY-MM)
2. มี header ของ (cycle, source, company, card_version) แล้ว -> คืน status=ALREADY_EXISTS (ใช้ภาพเดิม ไม่ถ่ายใหม่)
3. อ่าน config จาก source_registry (active=1): src_view, id_col, source_system, layout
   ไม่พบ -> หยุดด้วยข้อความ "ไม่พบ src_view ... ใน source_registry"
4. WIDE: อ่านรายชื่อคอลัมน์ข้อมูลจากตาราง approval_snapshot_<non_sap|sap> เอง
         เช็คว่า view ตรงกับตาราง snapshot (ขาด/เกินคอลัมน์ = หยุดก่อนเขียน) เช็คว่า id_col, company_code, _load_at มีใน view
5. SET TRANSACTION ISOLATION LEVEL SNAPSHOT (ตั้งก่อนเริ่ม txn) แล้ว autocommit=False
6. INSERT header (row_count = 0) -> ได้ snapshot_header_id
7. INSERT ... SELECT rows จาก src_view WHERE company_code = <บริษัท>   (statement เดียว)
8. UPDATE header.row_count = จำนวนแถวที่ INSERT จริง -> COMMIT
   คืน status=CLONED, snapshot_header_id, row_count
```

พฤติกรรมที่ต้องรู้
- ข้อ 6-8 อยู่ใน transaction เดียว ล้มกลางทาง = rollback ทั้ง header และ rows (ไม่เหลือภาพครึ่งๆ)
- ชน unique (2627/2601) ตอน INSERT header = มี clone อื่นของ scope เดียวกันชนะไปก่อน: ถ้าอ่าน header เจอ คืน `ALREADY_EXISTS`
- key ซ้ำใน view (`business_key` ซ้ำ) หรือ `business_key` เป็น NULL จะทำให้ INSERT rows ล้ม (unique / NOT NULL) ทั้ง clone ล้ม ไม่มีภาพถูกบันทึก การส่งการ์ดของบริษัทนั้นล้ม (`send_monthly` ข้ามไปบริษัทถัดไปและ exit 1)
- ค่าข้อมูลไม่ถูก normalize (ไม่ TRIM/CAST ยกเว้น `business_key`) ตาราง snapshot ชนิดคอลัมน์ตรงกับ `hr` ค่าที่ merge hash = ค่าที่อยู่ใน snapshot
- ถ้าตาราง snapshot ไม่มี หรือ view ไม่ตรงกับตาราง: ข้อความบอกคอลัมน์ที่ต่าง ดูวิธีแก้ที่ `wide_layout.md` หัวข้อ 6
- ถ้า DB ไม่อนุญาต snapshot isolation จะ error ชัด ไม่ถอยไป READ COMMITTED เงียบๆ (prerequisite ดูหัวข้อ 8)
- ส่งการ์ดซ้ำ version เดิม (เช่น PA ล้มแล้วรันใหม่) ได้ภาพเดิม ไม่ถ่ายใหม่ ภาพที่ได้จึงเป็นข้อมูล ณ ครั้งแรกที่ถ่าย
- `card_version` ใหม่ (resend / resubmit) ถ่ายภาพใหม่จาก `hr` ณ เวลานั้น

ฟังก์ชันช่วย: `get_header(...)` คืน header หรือ None, `count_rows(snapshot_header_id, source_key=...)` นับแถวจริงของภาพ (ใช้ตาราง WIDE เมื่อระบุ source_key ของ source แบบ WIDE), `summary_by_status(...)` สำหรับ WIDE คำนวณ Active / New Joiner / Resigned จากวันที่ในเดือนของ cycle (New Joiner = `scg_hiring_date` ในเดือน; Active = เข้างานก่อนเดือนและไม่ได้ออกก่อนเดือน; ไม่นับซ้ำ. Resigned: SAP = `employment_status_text` ไม่ใช่ 'Active' และ `termination_date` อยู่ในเดือนหรือว่าง (SAP ไม่ส่งวันที่ก็นับ จึงอาจรวมคนที่ออกก่อนเดือนที่ไม่มีวันที่); NON_SAP = `termination_reason`='Resignation' และ `termination_date` ในเดือน)

CLI สำหรับ debug: `py src/snapshot_source.py --source-key SAP_0250 --company 0250 --cycle 2027-01 --request-id SAP_0250:0250 --card-version 1`
(เขียน header + rows จริงลง DB)

---

## 4. Flow ตอนส่งการ์ด (`send_card.py`)

```
1. resolve config (source_registry + routing_rule) ไม่พบ = หยุด
2. clone_on_send            -> ภาพ + header (row_count)
3. summary_by_status        -> WIDE ได้ Active/New Joiner/Resigned (record_count = header.row_count)
4. export Excel จาก snapshot ขึ้น SharePoint (ข้ามเมื่อ --no-send หรือ SP_EXPORT_ENABLED=0; export ล้ม = ส่งการ์ดต่อโดยไม่มีปุ่ม View)
5. ปั้น payload แยกต่อผู้รับ (owner เสมอ + admin ถ้ามี) แต่ละคน event_id ของตัวเอง
6. ยิง Power Automate ทีละผู้รับ (ข้ามเมื่อ --no-send) ไม่มีใครรับได้เลย = error ไม่บันทึก PENDING
7. register_send -> approval_status PENDING (insert ใหม่ หรือ update ทับพร้อม card_version +1)
```

- clone ก่อนยิง PA เสมอ การ์ดจึงถือยอดจากภาพเดียวกับที่ merge จะใช้
- ถ้า PA ล้มหลัง clone ภาพที่ค้างไม่มีผลเสีย (ไม่มี status อ้างถึง) retry ที่ version เดิมได้ `ALREADY_EXISTS`
- `--no-send` ของ `send_card` (= `send_card(dry_run=True)`) ข้ามเฉพาะการยิง Power Automate (และการ export) **ยังเขียน snapshot + header + แถว PENDING** แล้วพิมพ์คำเตือน. `--dry-run` เป็นแผนล้วน (`plan_send`) ไม่เขียนอะไร
- resend หลังหมดอายุ และ `resubmit_card` (หลัง REJECTED/EXPIRED, `card_version`+1) ผ่านทาง `send_card` เดียวกัน (escalate เลิกใช้แล้ว) จึงถ่ายภาพใหม่ทุกครั้ง

---

## 5. Excel ปุ่ม View records (`sharepoint_export.py`)

- อ่านจาก snapshot ไม่ใช่ `hr` สด ใช้ `card_version` สูงสุดของ (cycle, source, company) ในตาราง snapshot ของระบบนั้น
- WIDE: คอลัมน์ = `company_code` + คอลัมน์ข้อมูล ยกเว้นคอลัมน์อ่อนไหวที่ซ่อนเป็นค่าเริ่มต้น (เลขบัตร เลขภาษี passport ประกันสังคม บัญชีธนาคาร เงินเดือน ฯลฯ) override ด้วย `EXPORT_HIDE_COLUMNS=col1,col2` (แทนรายการเริ่มต้น) หรือ `EXPORT_HIDE_COLUMNS=-` เพื่อไม่ซ่อน ตารางปลายทางยังเก็บคอลัมน์เหล่านี้ครบ
- ไฟล์: `{SP_DOC_LIBRARY}/{SP_ROOT_FOLDER}/{cycle}/{source_key}_{company}_{cycle}.xlsx` (sheet `records`) อัปโหลดผ่าน Microsoft Graph app-only เมื่อมี `SP_CLIENT_ID` + `SP_CLIENT_SECRET`
- ถ่ายใหม่ (resend) จะเขียนไฟล์ชื่อเดิมทับด้วยข้อมูลของภาพใหม่
- cell ข้อความที่ขึ้นต้นด้วย `=` ถูกบังคับเป็น text (กัน Excel formula)

---

## 6. merge อ่าน snapshot (`unified_load.merge_one`)

- `scan_unified` ส่ง `card_version` จาก `approval_status` ของการ์ดที่ APPROVED เข้า `merge_one(..., card_version=cv)` (ไม่ใช้ค่าจาก callback payload) และส่ง `source_system` ที่ประทับไว้ตอนส่งการ์ดเพื่อเลือกตาราง target
- merge ใช้ derived table ของ snapshot (`WHERE cycle_id, source_key, company_code, card_version`) แทน view ในทุก step
- ลำดับตรวจก่อนแตะ target (ไม่ผ่านข้อใด = rollback + เขียน `scan_load_log`)

| ลำดับ | ตรวจ | ผล |
|---|---|---|
| 1 | ไม่มี source_registry (active) หรือ routing_rule (active) หรือ target/snapshot ไม่ตรงกัน (WIDE) | `NO_CONFIG` |
| 2 | applock `(source, company)` ขอไม่ได้ | `FAILED_LOCK` |
| 3 | cycle guard: `cycle < ops.source_load_status.last_cycle_id` | `REJECTED_OLDER_CYCLE` (`load_status = SKIPPED_OLDER_CYCLE`) |
| 4 | ไม่มี header ของ `card_version` นี้ | `FAILED_NO_SNAPSHOT` |
| 5 | จำนวนแถวจริง ≠ `header.row_count` | `FAILED_SNAPSHOT_INCOMPLETE` |
| 6 | `business_key` เป็น NULL หรือซ้ำใน snapshot | `FAILED_DQ` |
| 7 | snapshot ว่าง (0 แถว) | `SKIPPED_EMPTY_SOURCE` |
| 8 | จำนวนแถวที่จะ DELETED เกินเกณฑ์ (ดู unified_operations_guide §1.3) | `FAILED_DELETE_THRESHOLD` |
| 9 | merge 3 step สำเร็จ | `LOADED` |
| - | exception ใดๆ | `FAILED_EXCEPTION` (rollback; `error_message` เก็บเฉพาะชื่อ exception + SQLSTATE) |

รายละเอียด step, การเขียน log และ freshness อยู่ที่ `unified_operations_guide.md` และ `log_logic_detail.md`

### 6.1 ความถูกต้องของ merge เมื่ออ่าน snapshot

เทียบกับแถว active ใน target ของ (source, company) เดียวกัน

| เคส | เงื่อนไข | ผล |
|---|---|---|
| INSERT | key อยู่ใน snapshot ไม่มี active ใน target | insert แถว ACTIVE |
| UPDATE | key อยู่ใน snapshot, `row_hash` ต่าง | ปิดเวอร์ชันเก่า + insert เวอร์ชันใหม่ |
| NOCHANGE | key อยู่ใน snapshot, `row_hash` เท่า | ข้าม |
| DELETE | แถว ACTIVE ใน target ไม่อยู่ใน snapshot | ปิดแถวเดิม + insert แถว `row_state = DELETED` |
| SKIP-DELETE | แถวใน target เป็น DELETED อยู่แล้ว ไม่อยู่ใน snapshot | ข้าม |
| RE-APPEAR | แถวใน target เป็น DELETED กลับมาอยู่ใน snapshot | ปิดแถว DELETED + insert ACTIVE |

`row_hash` คำนวณจากคอลัมน์ข้อมูลทั้งหมดตามลำดับ (NULL = `<NULL>`, คั่นด้วย `NCHAR(31)`) แบ่งเป็นก้อนละ 100 คอลัมน์เพราะ `CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์ แต่ละก้อนขึ้นต้นด้วย `CONVERT(NVARCHAR(MAX), N'')` เพื่อไม่ให้ถูกตัดที่ 4000 ตัวอักษร

---

## 7. Edge cases

1. **`hr` ว่างตอนส่ง:** header `row_count = 0` + 0 แถว → merge ได้ `SKIPPED_EMPTY_SOURCE` target ไม่ถูกแตะ การ์ดยัง approve ได้
2. **resend ก่อน approve (v1 → v2):** ภาพ v2 ถ่ายใหม่ ภาพ v1 คงอยู่ merge หยิบ version ที่ APPROVED
3. **การ์ด APPROVED ที่ไม่มี header (การ์ดเก่าก่อนมี snapshot หรือ header ถูกลบ):** merge ได้ `FAILED_NO_SNAPSHOT` ไม่เงียบ และไม่ fallback อ่าน `hr` สด (ปกติ `send_card` ไม่บันทึก PENDING ถ้า clone ล้ม จึงไม่ควรเกิดกับการ์ดใหม่)
4. **merge รันซ้ำ:** snapshot ไม่เปลี่ยน ผลเหมือนเดิม (`row_hash` ตรง = NOCHANGE) และ `scan_unified` ข้ามการ์ดที่ `load_status` เป็น `LOADED` / `SUPERSEDED` / `SKIPPED_OLDER_CYCLE`
5. **Reject:** ไม่แตะ target ภาพค้างเป็นหลักฐาน ลบตาม retention
6. **ปิดบริษัท (closure):** `merge_one(is_closing_run=True)` ไม่อ่าน snapshot (ปิดทั้งบริษัท)
7. **รัน `unified_load.py` มือ (`--source-key/--company/--all`):** CLI ไม่มี `--card-version` ใช้ `card_version = 1` เสมอ และไม่ update `approval_status.load_status` ใช้เพื่อ debug เท่านั้น

---

## 8. Concurrency / Prerequisite

- clone เป็น `INSERT ... SELECT` statement เดียวภายใต้ `SET TRANSACTION ISOLATION LEVEL SNAPSHOT` อ่าน point-in-time เดียว กันอ่านแถวซ้ำหรือข้ามแถวเมื่อ `hr` ถูกโหลดพร้อมกัน
- DB ต้องเปิด `ALLOW_SNAPSHOT_ISOLATION` ตรวจด้วย
  `SELECT is_read_committed_snapshot_on, snapshot_isolation_state_desc FROM sys.databases WHERE database_id = DB_ID()`
  (`sql/approval_snapshot.sql` รันคำสั่งนี้ท้ายไฟล์ แต่ไม่ ALTER DATABASE ให้)
- clone พร้อมกัน 2 ครั้ง: `UQ_snaph_scope` ทำให้ตัวที่สองได้ `ALREADY_EXISTS`
- merge อ่าน snapshot ที่ immutable จึงไม่ต้อง lock ภาพ ส่วน applock `NSMERGE_<source>_<company>` ใน `merge_one` กัน merge ชนกัน

---

## 9. Retention (`src/retention_purge.py`)

- snapshot ใช้กติกา **by-lifecycle** (ต่างจาก `scan_load_log` / `approval_log` ที่ลบตามเวลาล้วน)
- ลบ header ที่ `captured_at` เก่ากว่า cutoff (default 365 วัน ขั้นต่ำ 30 วัน) **และ** request ของมันจบ lifecycle แล้ว คือ `approval_status.status` เป็น `REJECTED` / `EXPIRED` หรือ (`APPROVED` และ `load_status = 'LOADED'`)
- ไม่ลบภาพของการ์ด PENDING หรือ APPROVED ที่ยังไม่ LOADED (merge ยังต้องใช้) การ์ดที่ `load_status` เป็น `FAILED`, `SKIPPED_EMPTY_SOURCE`, `SUPERSEDED`, `SKIPPED_OLDER_CYCLE` ไม่เข้าเกณฑ์ลบ
- ลบเป็นก้อนต่อ header: rows (ทั้ง `approval_snapshot` และตาราง WIDE ที่มีอยู่) ก่อน แล้วค่อยลบ header (ตาม FK)

---

## 10. Legacy: snapshot 7 คอลัมน์ (CANONICAL)

`approval.approval_snapshot` (คอลัมน์ `business_key`, `record_name`, `record_status`, `effective_date`, `attributes_json`, `source_as_of`) ใช้กับ source ที่ `source_registry.layout = 'CANONICAL'` เท่านั้น
ไม่มี source active ใช้แล้ว (`HR_POSITION` ถูกเลิกใช้) โค้ดยังอยู่เพื่อให้เทสต์เดิมรันต่อได้ (`tests/test_approval_snapshot.py` ฯลฯ)
เส้นทางนี้ normalize ตอน clone (`LTRIM(RTRIM())` ที่ `record_name` / `record_status`, CAST ชนิด) และ merge ใช้ hash แบบ 4 คอลัมน์ของเดิม ตาราง target ของเส้นทางนี้คือ `dbo.non_sap_target_old7` / `dbo.sap_target_old7` (ชื่อใน `src/target_systems.py`)

---

## 11. สรุปไฟล์

| ไฟล์ | หน้าที่ |
|---|---|
| `sql/approval_snapshot.sql` | สร้าง `approval_snapshot_header` + `approval_snapshot` (legacy) + รายงานสถานะ snapshot isolation |
| `sql/wide_non_sap.sql`, `sql/wide_sap.sql` | สร้าง `approval_snapshot_non_sap` / `_sap` และ target WIDE (สร้างโดย `scripts/gen_wide_ddl.py`) |
| `src/snapshot_source.py` | `clone_on_send`, `get_header`, `count_rows`, `summary_by_status` |
| `src/send_card.py` | clone → export → ยิง PA → register PENDING |
| `src/sharepoint_export.py` | export Excel จาก snapshot |
| `src/unified_load.py` | `merge_one` อ่าน snapshot ของ `card_version` ที่ APPROVED |
| `src/scan_unified.py` | ส่ง `card_version` และ `source_system` ของการ์ดที่ APPROVED เข้า `merge_one` |
| `src/retention_purge.py` | ลบภาพที่จบ lifecycle |
| `sandbox/_verify_wide_flow.py` | ตรวจ flow WIDE ครบ (clone → merge → เปลี่ยน/ลบ → snapshot รายเดือน) |
