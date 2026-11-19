# Design: Final Table รวมหลาย source (WIDE, SCD type 2)

เอกสารนี้อธิบายกฎของตารางปลายทางรวม `dbo.non_sap_target` / `dbo.sap_target` และ engine merge (`src/unified_load.py`, `src/wide_merge.py`)
ใช้ร่วมกับ `docs/wide_layout.md` (โครง WIDE, วิธีเพิ่ม source/บริษัท) และ `docs/schema_reference.md` (คอลัมน์/constraint ทุกตาราง)
โครงเดิมแบบ canonical 7 คอลัมน์อยู่ในหัวข้อ "ประวัติ" ท้ายเอกสาร (ไม่ใช่ design ที่ใช้งาน)

---

## 1. โจทย์

- source หลายแหล่ง (non-SAP 28+ บริษัท/ตาราง, SAP 1 source ต่อบริษัท) แต่ละบริษัทมีการ์ดอนุมัติของตัวเอง
- กด Approve การ์ดไหน merge เฉพาะ (source, company) นั้นเข้าตารางปลายทางของระบบนั้น
- ห้ามปนกัน: merge source A ไม่แตะแถวของ source B (รวม delete detection)
- 1 (source, company) มีการ์ด 1 ใบต่อรอบ (unique index `UX_status_one_card_per_company`)
- ตอบได้ว่า source ไหนสด ค้าง ล้ม ปิด (freshness)
- ข้อมูลที่ merge ต้องเป็นชุดเดียวกับที่ผู้อนุมัติเห็น (merge อ่านจาก snapshot ตอนส่งการ์ด ไม่อ่าน hr สด)

## 2. โครงสร้าง

| ระบบ | ต้นทาง (hr) | snapshot ตอนส่งการ์ด | ตารางปลายทาง | snapshot รายเดือน |
|---|---|---|---|---|
| NON_SAP | `hr.v_non_sap_<name>` (key `scg_employee_id`) | `approval.approval_snapshot_non_sap` | `dbo.non_sap_target` | `dbo.NON_SAP_<yyyyMM>` |
| SAP | `hr.v_sap_<code>` (key `personnel_number`) | `approval.approval_snapshot_sap` | `dbo.sap_target` | `dbo.SAP_<yyyyMM>` |

- 1 view = 1 source (`source_registry`, `layout='WIDE'`): `NON_SAP_<NAME>` หรือ `SAP_<code>` ทุก source ของระบบเดียวกันเขียนลงตารางเดียว แยกด้วย `source_key`
- ระบบของบริษัทมาจาก `COALESCE(routing_rule.source_system, source_registry.source_system)` (การ์ดประทับ `approval_status.source_system` ตอนส่ง และ scan_unified ส่งต่อให้ merge)
- ชื่อตารางกำหนดที่เดียวใน `src/wide_layout.py` (`TABLES`)
- ตารางปลายทางมีคอลัมน์ data เหมือน hr (ยกเว้น `company_code`, `_log_id`, `_load_at`): non-SAP 69, SAP 312 บวกคอลัมน์ key/ควบคุม (รายการเต็ม: schema_reference ข้อ 9)
- คอลัมน์ data ของ snapshot กับ target ต้องตรงกันทุกคอลัมน์ ไม่ตรง = merge หยุดด้วย `NO_CONFIG` ก่อนแตะข้อมูล

Schema ที่เกี่ยวข้อง: `approval` (config + state), `dbo` (ตารางปลายทาง + snapshot รายเดือน), `ops` (freshness) Power BI อ่านเฉพาะ view ใน `ops` และตาราง snapshot รายเดือน

## 3. กฎ SCD type 2

1 แถว = 1 เวอร์ชัน มี `is_active=1` ได้แถวเดียวต่อ (`source_key`, `company_code`, `business_key`) (unique index แบบ filtered `UQ_<table>_active`)

| สถานการณ์ | การเปลี่ยนแปลง |
|---|---|
| key ใหม่ใน snapshot | insert `row_state='ACTIVE'`, `is_active=1`, `valid_to` NULL |
| `row_hash` ต่างจากเวอร์ชัน active | ปิดเวอร์ชันเดิม (`is_active=0`, `valid_to=<เวลา merge>`) + insert เวอร์ชันใหม่ |
| key หายจาก snapshot (แถว `ACTIVE`) | ปิดเวอร์ชันเดิม + insert แถว `row_state='DELETED'` (`is_active=1`, `deleted_at`, ข้อมูลคัดลอกจากเวอร์ชันเดิม) ไม่ลบจริง |
| key ที่เป็น `DELETED` กลับมา | ปิดแถว `DELETED` + insert เวอร์ชัน `ACTIVE` ใหม่ |
| `row_hash` เท่าเดิม | ไม่ทำอะไร (nochange) |

หมายเหตุ: แถว `DELETED` มี `is_active=1` ดังนั้น snapshot รายเดือน (คัดลอก `is_active=1`) มีแถว DELETED ด้วย; ตัวนับ ACTIVE ใช้ `row_state='ACTIVE'` เท่านั้น
`valid_from`/`valid_to` เป็น DATETIME2(3) เวลาไทย, `cycle_id` CHAR(7) `YYYY-MM` (CHECK เดือน 01-12)
`load_batch_key` = `<cycle>:<source_key>:<company>` และ `request_id` = request ของการ์ด (ค่าเริ่มต้น `<source_key>:<company>`) ลงทุกแถวที่ merge เขียน

### row_hash
- `SHA2_256` ของคอลัมน์ data ทั้งหมดตามลำดับคอลัมน์ใน snapshot table ตัวคั่น `NCHAR(31)` ค่า NULL แทนด้วย `<NULL>`
- ชนิด date แปลงด้วย `CONVERT(NCHAR(10), x, 23)`, datetime ด้วย style 126, ชนิดอื่นที่ไม่ใช่ข้อความด้วย `CONVERT(NVARCHAR(100), x)`
- แบ่งเป็นก้อนละ 100 คอลัมน์ (`CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์) แต่ละก้อนขึ้นต้นด้วย `CONVERT(NVARCHAR(MAX), N'')` กัน `CONCAT` ตัดที่ 4000 ตัวอักษร
- ไม่รวม key, `source_as_of`, lineage (ไม่งั้นทุกแถวถูกมองว่าเปลี่ยนทุกรอบ)
- ฝั่งเทียบคำนวณจาก snapshot ในคำสั่ง SQL เดียวกับที่เขียน จึงตรงกันเสมอ
- เพิ่ม/ลบคอลัมน์ใน hr: ต้อง ALTER ทั้ง snapshot และ target (`docs/wide_layout.md` ข้อ 6) หลังเพิ่ม `row_hash` ของทุกแถวเปลี่ยน -> merge ครั้งถัดไปได้เวอร์ชันใหม่ทุกแถว 1 ครั้ง

### Collation
`source_key`, `company_code`, `business_key` เป็น `Latin1_General_100_CS_AS` ในตารางปลายทาง snapshot และ `ops.source_load_status` ทุกคำสั่ง join ใน merge ใส่ `COLLATE Latin1_General_100_CS_AS` ที่คอลัมน์ key ของ snapshot เอง ('AB01' กับ 'ab01' เป็นคนละ key)

## 4. merge_one: ลำดับและ guard

`merge_one(source_key, company, cycle, card_version, source_system)` ทำ 1 คู่ต่อ 1 transaction อ่านจาก snapshot ของ `card_version` ที่ APPROVED

| # | ขั้น | ผลเมื่อไม่ผ่าน (`scan_load_log.result`) |
|---|---|---|
| 1 | `source_registry.active=1` และ routing_rule `active=1` | `NO_CONFIG` |
| 2 | snapshot/target มีคอลัมน์ data ตรงกัน | `NO_CONFIG` (ข้อความบอกคอลัมน์ที่ต่าง) |
| 3 | `sp_getapplock` `NSMERGE_<source>_<company>` (Exclusive, owner = transaction, รอ 10 วินาที) | `FAILED_LOCK` |
| 4 | cycle guard (หลังได้ lock): `cycle < last_cycle_id` | `REJECTED_OLDER_CYCLE` (`scan_unified` ตั้ง `approval_status.load_status = SKIPPED_OLDER_CYCLE` สถานะสุดท้าย ไม่นับ fail) |
| 5 | ต้องมี header ของ `card_version` | `FAILED_NO_SNAPSHOT` (ไม่ fallback ไปอ่าน hr สด) |
| 6 | จำนวนแถวใน snapshot = `header.row_count` | `FAILED_SNAPSHOT_INCOMPLETE` |
| 7 | DQ: `company_code`/`business_key` NULL, หรือ `business_key` ซ้ำ | `FAILED_DQ` |
| 8 | snapshot ว่าง (0 แถว) | `SKIPPED_EMPTY_SOURCE` (target ไม่ถูกแตะ; เขียน status + log) |
| 9 | delete threshold | `FAILED_DELETE_THRESHOLD` |
| 10 | SCD2 3 steps (ข้อ 5) | |
| 11 | upsert `ops.source_load_status` + insert `scan_load_log` (`LOADED`) แล้ว commit | |

- ขั้น 1-9 ที่ไม่ผ่าน: rollback แล้วเขียน log (autocommit) ผลที่ขึ้นต้น `FAILED` เขียน `source_load_status` ด้วย (`last_result`, `last_attempt_at`) `REJECTED_OLDER_CYCLE` และ `NO_CONFIG` ไม่เขียน (ไม่ใช่ความล้มเหลวของข้อมูลใน target จะได้ไม่ทำให้ freshness เป็น FAILING ปลอม)
- exception ที่ไม่คาด: rollback แล้ว UPDATE `source_load_status` (`last_result='FAILED_EXCEPTION'`, `last_attempt_at`, เฉพาะแถวที่มีอยู่) และเขียน log `FAILED_EXCEPTION`
- `source_load_status` ของผลสำเร็จ (`LOADED`, `SKIPPED_EMPTY_SOURCE`, `CLOSED`) อยู่ใน transaction เดียวกับ merge และ log; `last_cycle_id` ไม่ถอยหลัง
- `post_snapshot` = ตาราง `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` ของรอบนั้นมีอยู่แล้วตอน merge (merge ทำตามปกติ แค่ติด flag ใน log)
- dry-run (`--dry-run`): ทำถึงขั้น 9 แล้ว rollback คืน `DRY_RUN` ใน dict ไม่เขียน log

### Delete threshold
นับแถว `ACTIVE` ของ (source, company) ที่ไม่อยู่ใน snapshot (จะถูกมาร์ค DELETED) ล้มเมื่อ
`จำนวน > SCAN_DELETE_MIN (default 10)` **และ** `จำนวน > pct x จำนวน ACTIVE ก่อน merge`
`pct` = `source_registry.delete_threshold_pct / 100` ถ้าตั้งค่าไว้ (ไม่ NULL/0) มิฉะนั้น `SCAN_DELETE_PCT` (default `0.20` = 20%)
กัน source ส่ง snapshot ว่าง/ขาดมาผิดแล้วล้าง target (ถ้า snapshot ว่างทั้งก้อนเข้าทาง `SKIPPED_EMPTY_SOURCE` ก่อนถึงขั้นนี้)

## 5. SCD2 3 steps (scope `source_key` + `company_code` ทุกคำสั่ง)

1. `close_changed`: ปิดเวอร์ชัน active ที่ `row_state='DELETED'` หรือ `row_hash` ต่างจาก snapshot (join ด้วย `company_code`, `business_key`)
2. `insert_new`: insert เวอร์ชัน `ACTIVE` ให้ทุก key ใน snapshot ที่ไม่เหลือเวอร์ชัน active (key ใหม่ + key ที่เพิ่งถูกปิดในขั้น 1)
3. `delete_detect`: เก็บ `row_sk` ของแถว `ACTIVE` ที่ไม่อยู่ใน snapshot ลง temp table ปิดแถวเหล่านั้น แล้ว insert แถว `DELETED` ที่คัดลอกข้อมูลจากเวอร์ชันที่ปิด (insert หลังปิด เพื่อให้ unique index `is_active=1` ผ่าน)

`inserted_count` = จำนวนเวอร์ชันที่ insert (ใหม่ + เปลี่ยน + กลับมา) · `updated_count` = จำนวนเวอร์ชันที่ปิดเพราะเปลี่ยน · `deleted_count` = แถว DELETED ที่เพิ่ม · `nochange_count` = `max(source_count - inserted_count, 0)`

### กันปนข้าม source (หลักการสำคัญสุด)
ทุกคำสั่งมี `WHERE t.source_key = @source AND t.company_code = @company` ก่อนเทียบกับ snapshot คำว่า "หายจาก source" ตัดสินเฉพาะใน scope นั้น แถวของ source อื่นไม่ถูกตีความว่าหาย
ชั้นที่สองระดับ DB: unique index มี `source_key` นำหน้า -> source A และ B ใช้ `business_key` เดียวกันได้ (คนละแถว)

ตรวจด้วย query:
```sql
-- นับ ACTIVE ต่อ source (merge A แล้วตัวเลขของ B/C ต้องไม่เปลี่ยน)
SELECT source_key, COUNT(*) FROM dbo.non_sap_target WHERE is_active=1 AND row_state='ACTIVE' GROUP BY source_key;
-- แถวที่ merge รอบหนึ่งแตะ ต้องมี source เดียว
SELECT DISTINCT source_key FROM dbo.non_sap_target WHERE load_batch_key = '2027-01:SAP_0250:0250';
```

## 6. closed_from_cycle (บริษัทปิด)

- `routing_rule.closed_from_cycle` (`YYYY-MM`, ตั้งด้วย SQL ไม่มีช่องใน SharePoint List) ต้องคง `active=1` ไว้จนงานปิดทำเสร็จ
- `scan_unified` เรียก `run_closures(cycle)`: เลือกคู่ที่ routing_rule `active=1`, registry `active=1`, `closed_from_cycle <= cycle` และ `(last_result IS NULL OR last_result <> 'CLOSED')` แล้วเรียก `merge_one(is_closing_run=True)`
  - ใช้ `<=` ไม่ใช่ `=` เพื่อให้รอบที่พลาดถูกตามเก็บในรอบถัดไป
  - เขียน `(last_result IS NULL OR ...)` เพราะคู่ที่ไม่เคยโหลดไม่มีแถวใน `source_load_status` (`NULL <> 'CLOSED'` เป็น UNKNOWN จะถูกข้าม)
- closing run: ไม่อ่าน snapshot, ข้าม cycle guard และ delete threshold, ทุกแถว `ACTIVE` ของ (source, company) ถูกปิดและ insert แถว `DELETED`, ผล `CLOSED`, `source_load_status.last_result='CLOSED'` (`source_as_of` = NULL, `active_rows` = 0)
- `send_monthly` ข้ามบริษัทที่ปิดแล้ว
- ผลต่อ snapshot รายเดือน: คู่ที่ `closed_from_cycle < cycle` และ `CLOSED` แล้ว ถูกตัดออกจากรายการที่ guard ต้องรอ; รอบที่ปิดเองยังรอผล `CLOSED` ก่อน snapshot (ภาพเดือนนั้นจึงมีแถว DELETED)
- ผลต่อ freshness: `CLOSED` (ไม่กลายเป็น STALE)

## 7. cycle guard
`cycle < last_cycle_id` ของ (source, company) -> `REJECTED_OLDER_CYCLE` อ่านหลังได้ applock (ไม่งั้น 2 worker ผ่าน guard พร้อมกัน) กันรอบเก่า approve ช้าทับรอบใหม่; ไม่แตะ `source_load_status`; ข้ามเมื่อเป็น closing run
ใน `scan_unified` ผลนี้ตั้ง `approval_status.load_status='FAILED'` และนับเป็น fail (snapshot รายเดือนถูกข้าม)

## 8. Freshness (`ops`)

- `ops.source_load_status` เก็บสถานะล่าสุดต่อ (source, company); `ops.v_source_freshness` แปลงเป็น `NEVER_LOADED` / `CLOSED` / `FAILING` / `STALE` / `OK`; `ops.v_source_sla_history` ดึงประวัติจาก `scan_load_log` (นิยามเต็ม: schema_reference ข้อ 11)
- `source_as_of` = MAX(`_load_at`) ของ snapshot ที่โหลด
- view `v_source_freshness` ครอบคลุมทั้ง NON_SAP และ SAP (ไม่กรองระบบ) มีคอลัมน์ `source_system = COALESCE(routing_rule.source_system, source_registry.source_system)` (migration `sql/migrate_freshness_all_systems.sql`; ติดตั้งใหม่ใช้ `sql/ops_freshness.sql`)
- SLA ต่อ source: `expected_refresh_days` (default 30), `grace_days` (default 0)

## 9. Concurrency

- merge ต่อ (source, company) ถือ applock ระดับ transaction; merge + log + `source_load_status` อยู่ใน transaction เดียว
- `clone_on_send` และ snapshot รายเดือนอ่านใต้ SNAPSHOT isolation (ต้องเปิด `ALLOW_SNAPSHOT_ISOLATION` บน DB) ไม่บล็อก merge
- snapshot รายเดือนถือ applock ระดับ session ต่อ (ระบบ, รอบ) `<NON_SAP|SAP>_SNAPSHOT_<yyyyMM>` (ขอไม่ได้ใน 5 วินาที = `SNAPSHOT_FAILED`)
- ไม่มี queue: `scan_unified` เรียก `merge_one` ตรงแบบลำดับ (`ops.merge_queue` ไม่เคยถูกสร้าง)

## 10. snapshot รายเดือน
`src/snapshot_unified.py snapshot_all(cycle)` สร้าง `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>` = คัดลอกทุกแถว `is_active=1` ของตารางปลายทางระบบนั้น (ทุก source) กฎ guard (กลุ่ม A/B/C), `--force`, `--overwrite`, BLOCKED เมื่อมีทั้ง WIDE และ CANONICAL active, และ exit code: ดู schema_reference หัวข้อ "Snapshot รายเดือน"

## 11. เทสต์ที่ควรมี

- merge source A ไม่แตะแถวของ B/C (insert, update, delete) และ key เดียวกันข้าม source อยู่ได้
- ปิด (A, company X) ไม่แตะ (B, company X)
- closure ผ่านแม้เกิน delete threshold; ปิดซ้ำไม่ทำอะไร (ข้ามเพราะ `CLOSED`); ปิดบริษัทที่ไม่เคยโหลดได้
- snapshot รายเดือนของรอบที่ปิดมีแถว DELETED ของบริษัทนั้น; หลังปิดสำเร็จ guard ไม่บล็อกตลอดไป
- snapshot ว่าง -> `SKIPPED_EMPTY_SOURCE` target ไม่เปลี่ยน
- ไม่มี header -> `FAILED_NO_SNAPSHOT`; แถวไม่ครบ -> `FAILED_SNAPSHOT_INCOMPLETE`; key ซ้ำ/NULL -> `FAILED_DQ`
- delete เกินเกณฑ์ (> 10 แถว และ > 20% หรือ `delete_threshold_pct`) -> `FAILED_DELETE_THRESHOLD`; ไม่เกินเกณฑ์ผ่าน
- approve cycle เก่าหลัง cycle ใหม่ -> `REJECTED_OLDER_CYCLE` และ `source_load_status` ไม่เปลี่ยน; `scan_unified` ตั้ง `load_status = SKIPPED_OLDER_CYCLE` (ไม่นับ fail, snapshot รายเดือนยังถ่าย, guard นับว่าครบ ไม่อยู่กลุ่ม A, ไม่ถูกหยิบซ้ำ)
- merge หลังสร้าง snapshot รายเดือนของรอบ -> `post_snapshot=1`
- `FAILED_*` ทำให้ freshness (NON_SAP และ SAP) เป็น FAILING และคง `last_loaded_at`/`active_rows` เดิม; `NO_CONFIG`/`REJECTED_OLDER_CYCLE` ไม่เปลี่ยน freshness
- merge รอบที่สอง hash เท่าเดิม -> `inserted=0`, `updated=0`
- snapshot กับ target ต่างคอลัมน์ -> `NO_CONFIG` ไม่แตะข้อมูล
- ไม่มี rule SAP active **และ** `dbo.sap_target` ไม่มีแถว `is_active=1` -> `snapshot_all` ได้ `SNAPSHOT_NOT_APPLICABLE` สำหรับ SAP (ถ้ายังมีแถว active เช่นทุกบริษัทปิดแล้ว ยัง snapshot ตามปกติ)
- snapshot รายเดือน: guard กลุ่ม A/B/C -> BLOCKED (กลุ่ม A แสดงสถานะการ์ดของแต่ละคู่ ถ้า REJECTED/EXPIRED ให้ `resubmit_card.py`); `--force` ผ่าน; มีอยู่แล้ว -> SKIPPED; `--overwrite` แทนที่แบบ atomic

---

## ประวัติ: จากโครง canonical 7 คอลัมน์ ไป WIDE

| หัวข้อ | โครงเดิม (CANONICAL) | ปัจจุบัน (WIDE) |
|---|---|---|
| ตารางปลายทาง | key + `record_name`, `record_status`, `effective_date`, `attributes_json` (ฟิลด์ที่เหลือใน JSON) | คอลัมน์เหมือน hr ทุกคอลัมน์ (non-SAP 69, SAP 312) |
| ต้นทาง | view `src.v_<source_key>` ที่เขียนเองต่อ source, ตรวจ canonical contract (type/ความยาว/คอลัมน์ครบ) | `hr.v_*` ตรงๆ ไม่มี schema `src` ตรวจแค่ว่าคอลัมน์ตรงกับ snapshot/target |
| `row_hash` | 4 คอลัมน์ canonical | ทุกคอลัมน์ data เป็นก้อนละ 100 |
| snapshot ตอนส่งการ์ด | `approval.approval_snapshot` (7 คอลัมน์) | `approval_snapshot_non_sap` / `_sap` |
| ลงทะเบียน source | seed แถว registry มือ + เขียน view | sync หา source จาก Company+System แล้วลงทะเบียนอัตโนมัติ (`source_registry.layout='WIDE'`) |
| ชื่อตารางเก่า | `dbo.non_sap_target`, `dbo.sap_target` | เปลี่ยนเป็น `dbo.non_sap_target_old7`, `dbo.sap_target_old7`; ชื่อเดิมเป็นของตาราง WIDE |
| cancel | `cancel_approval.py` + recompute freshness | ถอดแล้ว |
| queue | ออกแบบ `ops.merge_queue` (async) | ไม่ได้ทำ |

ส่วนที่ไม่เปลี่ยน: กัน source ปนด้วย `source_key`, SCD2 3 steps, soft delete, delete threshold, cycle guard หลัง applock, closure ด้วย `closed_from_cycle`, freshness (`source_load_status`), snapshot รายเดือน

**legacy (CANONICAL, only used by old tests):** `merge_one` ยังมีเส้นทางสำหรับ source ที่ `source_registry.layout='CANONICAL'` ใช้ตาราง `*_old7`, `approval.approval_snapshot` และสูตร hash 4 คอลัมน์; `scan_load.py` / `snapshot.py` / `dbo.hr_position_target` ไม่ schedule แล้ว ไม่มี source active ใช้ ดู schema_reference ข้อ 12
