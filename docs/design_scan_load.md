# Design: โหลดข้อมูลเข้า Target หลัง Approve (scan วันที่ 1) และ snapshot รายเดือน

ตรงกับโค้ดปัจจุบัน: `src/scan_unified.py` (ตัวคุม), `src/unified_load.py` (`merge_one`, `run_closures`),
`src/wide_merge.py` (3 ขั้น SCD2 แบบ WIDE), `src/snapshot_unified.py` (snapshot รายเดือน).
ตาราง/คอลัมน์ ดู `docs/wide_layout.md` · ขั้นตอนระดับ flow ดู `docs/flow_reference.md`

> เวอร์ชันเดิมของเอกสารนี้อธิบาย `scan_load.py` + `dbo.hr_position_target` (อ่าน source สด, key = `position_id`).
> ทั้งหมดนั้นเลิกใช้แล้ว เหลือเป็น legacy ดูหัวข้อสุดท้าย

---

## 0. ข้อกำหนดและข้อจำกัด

- **1 การ์ด = 1 บริษัท = 1 (source_key, company)**; unique index `UX_status_one_card_per_company` (`cycle_id`, `source_key`, `routing_value`) กันการ์ดซ้ำในรอบเดียว
- **merge อ่านจาก snapshot ตอนส่งการ์ด** (`card_version` ที่ถูก APPROVE) ไม่อ่าน `hr` สด → ข้อมูลที่เปลี่ยนใน `hr` หลังส่งการ์ดไม่เข้ารอบนั้น
- **ถ้าบริษัทมีหลายการ์ด APPROVED ที่ยังไม่โหลดในรอบเดียวกัน** (ปกติไม่เกิดเพราะ unique index) เลือกใบ `responded_at` ล่าสุด (เท่ากันใช้ `card_version` สูงกว่า) ใบอื่น → `load_status = SUPERSEDED`
- **cutoff:** `--cutoff` (ISO, ต้องมี offset) เทียบกับ `responded_at` แบบ `<`; ไม่ระบุ = ตอนนี้ (ICT). ค่าที่ไม่มี offset จะถูกตีความเป็นเวลาของเครื่องที่รัน
- **รันทีละ (source, company) ต่อ transaction** และกันรันซ้อนด้วย `sp_getapplock` ชื่อ `NSMERGE_<source_key>_<company>` (รอ 10 วินาที, ขอไม่ได้ → `FAILED_LOCK`)
- **ไม่มี cancel หลังโหลด:** flow cancel ถูกถอดออกแล้ว (`approval_status.status` มีแค่ PENDING/APPROVED/REJECTED/EXPIRED). การย้อนข้อมูลที่โหลดแล้วเป็นงานมือ
- **แถวออกจากสถานะ ACTIVE ได้ 3 ทาง:** hash เปลี่ยน (ปิดเวอร์ชันเก่า), หายจาก snapshot (มาร์ค DELETED), หรือปิดบริษัท (closure)

---

## 1. ภาพรวม (ต่อ 1 บริษัทที่ APPROVED)

```
การ์ด APPROVED (cycle YYYY-MM)  ──วันที่ 1 03:00──►  scan_unified --cycle YYYY-MM
   merge_one(source, company, cycle, card_version):
     1 cfg: source_registry.active=1 และ routing_rule.active=1   ไม่ผ่าน -> NO_CONFIG
     2 ตาราง snapshot/target ของระบบ (SAP/NON_SAP) คอลัมน์ตรงกัน   ไม่ตรง -> NO_CONFIG
     3 applock                                                    ขอไม่ได้ -> FAILED_LOCK
     4 cycle guard: cycle < last_cycle_id                          -> REJECTED_OLDER_CYCLE
     5 snapshot header ต้องมี (cycle, source, company, card_version)  ไม่มี -> FAILED_NO_SNAPSHOT
     6 COUNT(rows) ต้องเท่ากับ header.row_count                       ไม่เท่า -> FAILED_SNAPSHOT_INCOMPLETE
     7 DQ: company_code/business_key เป็น NULL หรือ business_key ซ้ำ  -> FAILED_DQ
     8 snapshot ว่าง (0 แถว)                                         -> SKIPPED_EMPTY_SOURCE (ไม่แตะ target)
     9 delete threshold                                             -> FAILED_DELETE_THRESHOLD
    10 SCD2 3 ขั้น (ดู §4) + upsert ops.source_load_status + เขียน scan_load_log + COMMIT
```

ทุก guard ที่ล้มจะ rollback และไม่แตะ target. `FAILED_*` เขียนแถวใน `scan_load_log` และตั้ง `ops.source_load_status.last_result`/`last_attempt_at`
(เก็บ `last_loaded_at`/`active_rows` ครั้งที่สำเร็จล่าสุดไว้) ทำให้ `ops.v_source_freshness` ขึ้น `FAILING`. `NO_CONFIG` และ `REJECTED_OLDER_CYCLE` เขียนแค่ `scan_load_log`
(ไม่ทำให้ freshness ขึ้น FAILING). exception ที่ไม่คาดคิด → `FAILED_EXCEPTION` พร้อม `error_message` = ชื่อ class + SQLSTATE เท่านั้น (ไม่เก็บค่าข้อมูล)

---

## 2. Business key และตารางปลายทาง

- business key = (`source_key`, `company_code`, `business_key`) โดย `business_key` มาจากคอลัมน์ `source_registry.id_col`
  (`scg_employee_id` สำหรับ `NON_SAP_<NAME>`, `personnel_number` สำหรับ `SAP_<code>`) ตอน clone (`LTRIM/RTRIM`)
- ปลายทางเลือกตามระบบของบริษัท (`routing_rule.source_system` ถ้าไม่ตั้งใช้ของ `source_registry`): `dbo.non_sap_target` หรือ `dbo.sap_target`
  (ชื่อกำหนดที่ `src/wide_layout.py` `TABLES`); SAP ทุกบริษัทลงตารางเดียว แยกกันด้วย `source_key`
- คอลัมน์ข้อมูล = ทุกคอลัมน์ของ `hr` ยกเว้น `company_code`, `_log_id`, `_load_at` (non-SAP 69, SAP 312) + คอลัมน์ควบคุม
  `row_sk, source_key, company_code, business_key, row_hash, valid_from, valid_to, is_active, row_state, source_system, cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at`
- unique index `UQ_<target>_active` บน (`source_key`, `company_code`, `business_key`) `WHERE is_active = 1` → 1 key มีเวอร์ชัน active ได้แถวเดียว
- `valid_from` / `valid_to` = **เวลา job รันจริง** (datetime, ICT) ไม่ใช่วันที่ 1 ของ cycle; `loaded_at` = เวลาที่ insert; `source_as_of` = `_load_at` ของ `hr` ที่ติดมากับ snapshot;
  `load_batch_key` = `cycle:source_key:company`

### นิยาม 2 แกน

| สถานะจริง | query |
|---|---|
| ใช้งานได้จริงตอนนี้ | `is_active=1 AND row_state='ACTIVE'` |
| ถูกลบ/ปิดบริษัทแล้ว | `is_active=1 AND row_state='DELETED'` |
| ประวัติเก่า | `is_active=0` |

---

## 3. row_hash

คำนวณฝั่ง SQL ที่เดียว (`wide_merge.hash_expr`) ทั้งฝั่ง snapshot และ target: `HASHBYTES('SHA2_256', ...)` ของ **ทุกคอลัมน์ข้อมูลตามลำดับคอลัมน์**
คั่นด้วย `NCHAR(31)`; แต่ละค่า `COALESCE(<ค่า>, N'<NULL>')`; ชนิดข้อมูลแปลงดังนี้: ข้อความใช้ตรงๆ, `date` → `CONVERT(NCHAR(10), x, 23)`,
`datetime/datetime2/smalldatetime` → style 126, อื่นๆ → `CONVERT(NVARCHAR(100), x)`. **ไม่ trim** ค่าในขั้น hash
(snapshot ของ WIDE เก็บค่าตามที่ `hr` ส่งมา trim เฉพาะ `business_key`)

แบ่งเป็นก้อนละ **100 คอลัมน์** ก้อนละ `CONCAT(CONVERT(NVARCHAR(MAX), N''), ..., NCHAR(31))` แล้วต่อก้อนด้วย `+`
(เหตุผล: `CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์ และต้องเริ่มจาก NVARCHAR(MAX) กันตัดที่ 4000 ตัวอักษร)
ผลคือเพิ่มคอลัมน์ข้อมูลใน `hr` → hash ของทุกแถวเปลี่ยน → merge ถัดไปได้เวอร์ชันใหม่ของทุกคน 1 ครั้ง

---

## 4. 3 ขั้น SCD2 (ทุกคำสั่งกรอง `source_key` + `company_code`, เทียบด้วย collation `Latin1_General_100_CS_AS`)

| ขั้น | เงื่อนไข | การกระทำ | นับใน log |
|---|---|---|---|
| 1 close_changed | key อยู่ใน snapshot และเวอร์ชัน active เป็น `DELETED` **หรือ** `row_hash` ต่างจาก hash ของ snapshot | `is_active=0`, `valid_to=<เวลารัน>` | `updated_count` |
| 2 insert_new | key ใน snapshot ที่ **ไม่มีแถว `is_active=1`** เหลืออยู่ (ใหม่ / เพิ่งปิดในขั้น 1 / re-appear) | insert `ACTIVE`, `is_active=1`, `valid_to=NULL`, คำนวณ `row_hash` | `inserted_count` |
| 3 delete_detect | เวอร์ชัน `is_active=1 AND row_state='ACTIVE'` ที่ key **ไม่อยู่ใน snapshot** | ปิดของเดิม แล้ว insert แถว `DELETED` (`is_active=1`, `deleted_at=ตอนนี้`) | `deleted_count` |

- hash เท่าเดิม → ไม่ทำอะไร (`nochange_count = max(source_count − inserted, 0)`)
- แถว `DELETED` ที่ key ยังไม่กลับมาใน snapshot → ข้าม (ไม่สร้าง DELETED ซ้ำ)
- แถว `DELETED` ที่ key กลับมาใน snapshot → ขั้น 1 ปิด DELETED, ขั้น 2 insert ACTIVE ใหม่ (re-appear)
- แถว `DELETED` ที่สร้างในขั้น 3 **copy ค่าข้อมูลและ `row_hash` จากเวอร์ชัน ACTIVE ล่าสุด** (ใช้ตาราง temp `#wide_del` เก็บ `row_sk` ที่ปิด)
  ส่วน `cycle_id`, `request_id`, `load_batch_key` เป็นของรอบที่ตรวจพบ
- merge รอบเดิมซ้ำ (การ์ด `LOADED` แล้ว) ไม่ถูกหยิบโดย scan; เรียก `merge_one` ซ้ำตรงๆ ได้ผล `LOADED` ที่ `inserted=updated=deleted=0`

### Delete threshold

หยุดด้วย `FAILED_DELETE_THRESHOLD` เมื่อ `active_before > 0` **และ** จำนวนที่จะถูกมาร์ค DELETED `> SCAN_DELETE_MIN` (default 10, **มากกว่า**ไม่ใช่เท่ากับ)
**และ** `> pct × active_before` โดย pct = `source_registry.delete_threshold_pct / 100` ถ้าตั้งไว้ ไม่งั้น `SCAN_DELETE_PCT` (default 0.20).
โหลดครั้งแรก (`active_before = 0`) ไม่ติด guard นี้. closure ข้าม guard นี้

### snapshot ว่าง / บริษัทที่ไม่เหลือพนักงาน

snapshot ที่ `row_count = 0` (header มีแต่ไม่มีแถว) → `SKIPPED_EMPTY_SOURCE` target ไม่ถูกแตะ (ไม่ถือว่าบริษัทปิด). การปิดบริษัทจริงต้องทำผ่าน closure (§5)

---

## 5. Closure (ปิดบริษัท)

- ตั้ง `routing_rule.closed_from_cycle = 'YYYY-MM'` ด้วย SQL **ขณะ rule ยัง active** (ไม่มีช่องใน SharePoint List)
- `run_closures(cycle)` เลือกคู่ (source, company) ที่ rule และ source ยัง active, `closed_from_cycle <= cycle`, และ `ops.source_load_status.last_result` ไม่ใช่ `CLOSED`
  แล้วเรียก `merge_one(is_closing_run=True)`: ข้าม cycle guard / snapshot / DQ / delete threshold, ปิดทุกแถว `ACTIVE` และเพิ่มแถว `DELETED` ให้ทุกแถว, ผล `CLOSED`
- `send_monthly` ข้ามบริษัทที่ `closed_from_cycle <= cycle`
- ตั้ง `Active = No` ใน List **หลัง** เห็นผล `CLOSED` แล้วเท่านั้น (rule ที่ไม่ active จะไม่ถูก closure หยิบ)
- รันซ้ำไม่ทำอะไร (คู่ที่ `last_result = CLOSED` ถูกกรองออก). `py src/unified_load.py --closures --cycle YYYY-MM [--system SAP|NON_SAP]` รันเฉพาะส่วนนี้ได้

---

## 6. ค่าที่บันทึก

| ที่ | ค่า |
|---|---|
| `approval_status.load_status` | `LOADED` (+`loaded_at`), `SKIPPED_EMPTY_SOURCE`, `SUPERSEDED`, `SKIPPED_OLDER_CYCLE` (ผล `REJECTED_OLDER_CYCLE` = สถานะสุดท้าย ไม่นับ fail ไม่ถูกหยิบซ้ำ), `FAILED` (ผลอื่นทุกชนิดรวม `NO_CONFIG`/`FAILED_*`), `NULL` = ยังไม่ถึงรอบโหลด |
| `scan_load_log.result` | `LOADED`, `CLOSED`, `SKIPPED_EMPTY_SOURCE`, `NO_CONFIG`, `REJECTED_OLDER_CYCLE`, `FAILED_*` (`FAILED_DQ`, `FAILED_LOCK`, `FAILED_NO_SNAPSHOT`, `FAILED_SNAPSHOT_INCOMPLETE`, `FAILED_DELETE_THRESHOLD`, `FAILED_EXCEPTION`), `SNAPSHOT*` — `run_id = unified:<cycle>`, `dry_run` เป็น 0 เสมอ (dry-run ไม่เขียนแถวผลสำเร็จ) |
| `ops.source_load_status` (PK source_key, company_code) | `last_cycle_id` (ไม่ถอยหลัง), `last_result`, `last_loaded_at`, `last_attempt_at`, `source_as_of`, `active_rows` |

`ops.v_source_freshness` (flag `NEVER_LOADED`/`CLOSED`/`FAILING`/`STALE`/`OK`) ครอบคลุมทั้ง NON_SAP และ SAP (ไม่กรองระบบ) มีคอลัมน์ `source_system = COALESCE(routing_rule.source_system, source_registry.source_system)` ตาม `sql/ops_freshness.sql` (migration `sql/migrate_freshness_all_systems.sql`)
(ตรวจกับ DB จริงแล้วว่า view มีเงื่อนไขนี้ → source แบบ SAP ไม่ปรากฏใน view นี้)

หมายเหตุ dry-run: `scan_unified --dry-run` ไม่ merge/ไม่ mark/ไม่ snapshot แต่ guard ที่ล้มก่อนถึงขั้น dry-run (เช่น `NO_CONFIG`, `FAILED_NO_SNAPSHOT`, `FAILED_DQ`) ยังเขียนแถวลง `scan_load_log`
(และ `FAILED_*` ตั้ง `ops.source_load_status`) ตามโค้ดของ `merge_one`

---

## 7. Monthly snapshot `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` (`snapshot_unified.py`)

ถ่ายภาพ **ทุกแถว `is_active=1`** ของตารางปลายทางทั้งตาราง (รวมทุก source/บริษัท และแถว `DELETED` ที่ยัง active) ลง `dbo.<ระบบ>_<yyyyMM>` (schema ปรับได้ด้วย `SNAPSHOT_SCHEMA`)
คอลัมน์ = ทุกคอลัมน์ของ target ยกเว้น `row_sk` + `snapshot_cycle` + `snapshot_taken_at`; PK (`source_key`, `company_code`, `business_key`)

- **ระบบ:** `scan_unified` เรียก `snapshot_all`: **NON_SAP ถูกทำเสมอ**, **SAP ทำเมื่อมี rule active ที่ resolve เป็น SAP หรือ `dbo.sap_target` ยังมีแถว `is_active=1`** (เช่นทุกบริษัท SAP ปิดแล้ว ตารางยังเก็บแถวไว้) ไม่มีทั้งสองอย่าง (deployment ที่ไม่เคยมีข้อมูล SAP) → `SNAPSHOT_NOT_APPLICABLE`, exit 0.
  สั่งรายระบบได้ `py src/snapshot_unified.py --cycle YYYY-MM --system SAP|NON_SAP [--force] [--overwrite]`
- **ระบบที่ไม่มี rule active เลย** ยังถ่ายจากตาราง WIDE ได้ (ไม่ตกไปใช้ตาราง legacy ที่ว่าง) ถ้าไม่มี source แบบ CANONICAL ที่ active อยู่
- **ตารางมีอยู่แล้ว** → `SNAPSHOT_SKIPPED` เว้นแต่ `--overwrite` (สลับแบบ atomic)
- **guard ความครบ** ต่อคู่ (source, company) ของ rule ที่ active (ตัดคู่ที่ `closed_from_cycle < cycle` และ `last_result = CLOSED` ออก; ในรอบที่ปิดเอง ผล `CLOSED` นับว่าครบ) ดูผลล่าสุดใน `scan_load_log` ของ cycle นั้น (ไม่รวม `SNAPSHOT*`, `dry_run=0`):

| กลุ่ม | เงื่อนไข | ผล |
|---|---|---|
| ผ่าน | `LOADED`, `CLOSED`, `REJECTED_OLDER_CYCLE` (โหลดรอบที่ใหม่กว่าไปแล้ว ไม่มีอะไรของรอบนี้ต้องโหลดอีก) | — |
| ผ่าน | `SKIPPED_EMPTY_SOURCE` และรอบก่อนหน้าเป็น `SKIPPED_EMPTY_SOURCE`/`CLOSED`/ไม่มี baseline | ผ่าน |
| **A** | ไม่มีผล scan เลยในรอบนี้ (ยังไม่ approve / REJECTED / EXPIRED-LAPSED / ไม่ถูกหยิบ) หรือผลล่าสุดเป็นค่าอื่นที่ไม่อยู่ในกลุ่มอื่น | `BLOCKED` |
| **B** | ผลล่าสุด `NO_CONFIG` หรือขึ้นต้น `FAILED` | `BLOCKED` |
| **C** | `SKIPPED_EMPTY_SOURCE` ตอนนี้ แต่ baseline รอบก่อนเป็น `LOADED` (เคยมีข้อมูลแล้วว่างลง) | `BLOCKED` |

  `BLOCKED` → เขียน `scan_load_log` `SNAPSHOT_BLOCKED` (exit 2) เว้นแต่ `--force` (บันทึก `FORCED` + รายการที่ขาด). บริษัทที่ **การ์ด REJECTED** ไม่ถูกโหลดและบล็อก snapshot ของระบบนั้น (กลุ่ม A)
  ข้อความ BLOCKED กลุ่ม A แสดงสถานะการ์ดของทุกคู่ในวงเล็บ เช่น `[A] ไม่มีผล scan (สถานะการ์ดในวงเล็บ): SAP_0250/0250(REJECTED)` (สถานะ: `PENDING`, `REJECTED`, `EXPIRED`, `APPROVED` = อนุมัติแล้วแต่ยังไม่โหลด, `NO_CARD`) พร้อมบรรทัดแนะนำให้ส่งการ์ดใหม่ด้วย `src/resubmit_card.py` แล้วรัน `scan_unified` ซ้ำ หรือใช้ `--force`. `run_guard()` คืนคีย์ `group_a_card` = `{"source/company": status}`. หลังการ์ดใหม่ถูก approve และ scan_unified รอบเดิมซ้ำ ถ้า snapshot ของเดือนนั้นมีแล้วให้ `snapshot_unified.py --overwrite`
  จนกว่าจะ `--force` หรือปิด rule ของบริษัทนั้น
- **mixed layout:** ระบบที่มีทั้ง source WIDE และ CANONICAL ที่ active พร้อมกัน → `SNAPSHOT_BLOCKED` (`reason=mixed_layouts`) เพราะ snapshot เดียวครอบสองตารางไม่ได้ (ใช้ `--force` ก็ไม่ผ่าน)
- **4 เฟส:** 0 สร้าง `<ชื่อ>__tmp` · 1 transaction ใต้ SNAPSHOT isolation (นับ `is_active=1` + `SELECT INTO`) · 2 เพิ่ม PK · 3 transaction: DROP ตารางเดิม + `sp_rename` ตาราง/PK + เขียน log.
  applock `<NON_SAP|SAP>_SNAPSHOT_<yyyyMM>` กันรันซ้อน. เพิ่ม PK ล้ม → `SNAPSHOT_FAILED` (exit 1)
- ผล: `SNAPSHOT` (exit 0), `SNAPSHOT_SKIPPED` (0), `SNAPSHOT_BLOCKED` (2), `SNAPSHOT_FAILED` (1), และ `SNAPSHOT_NOT_APPLICABLE` (0, เฉพาะ `snapshot_all` ของระบบ SAP ที่ไม่มีทั้ง rule active และแถว active ในตารางปลายทาง; ไม่เขียน log).
  exit รวม = ค่าที่แย่สุด (1 > 2 > 0). `SNAPSHOT_FAILED` เกิดจาก ADD PK ล้ม (เขียน log) หรือขอ applock ไม่ได้ (rc < 0, ไม่เขียน log). `SNAPSHOT_BLOCKED` แบบ mixed layout เขียน log `error_message = mixed WIDE + CANONICAL...`
- scheduler เรียกผ่าน `scan_unified` **ไม่ส่ง `--force`/`--overwrite`** (ให้คนตัดสินเอง)

---

## 8. exit code ของ scan_unified

| exit | เมื่อ |
|---|---|
| 0 | merge/closure ผ่านหมด และ snapshot ทุกระบบเป็น `SNAPSHOT` / `SNAPSHOT_SKIPPED` / `SNAPSHOT_NOT_APPLICABLE` (หรือใช้ `--no-snapshot`/`--dry-run`; `--dry-run` เป็น 0 เสมอ). ถ้าไม่มีการ์ดให้โหลดแต่ยังมี rule active ที่ไม่มีผล scan → snapshot `BLOCKED` = exit 2 |
| 1 | มี merge/closure ล้ม (snapshot ถูกข้ามทั้งหมด) หรือ snapshot `FAILED` |
| 2 | merge/closure ผ่านหมด แต่ snapshot รายเดือน `BLOCKED` |

---

## 8b. CLI รันมือของ `unified_load.py` (ไม่ผ่าน scan_unified)

| คำสั่ง | ทำอะไร | ข้อควรรู้ |
|---|---|---|
| `--source-key S --company C --cycle YYYY-MM [--request-id R] [--dry-run]` | `merge_one` 1 คู่ | อ่าน snapshot ของ `card_version = 1` เสมอ (ไม่มี option เลือก version); **ไม่** ตั้ง `approval_status.load_status` |
| `--all --cycle YYYY-MM [--system SAP\|NON_SAP] [--dry-run]` | `merge_one` ทุกคู่ที่ rule+source active และ `last_result <> CLOSED` | ไม่ดูสถานะการ์ด (ไม่ต้อง APPROVED) อ่าน `card_version = 1` เสมอ; ไม่ใช่ที่ scheduler เรียก |
| `--closures --cycle YYYY-MM [--system ...]` | `run_closures` | เหมือนที่ `scan_unified` เรียก |

exit code ของโหมด batch: 1 ถ้ามีผลขึ้นต้น `FAILED` หรือ `NO_CONFIG`, ไม่งั้น 0 (โหมดคู่เดียวคืน 0 เสมอ)

---

## 9. Legacy (CANONICAL, only used by old tests)

เส้นทางเดิมแบบ 7 คอลัมน์ (`record_name`, `record_status`, `effective_date`, `attributes_json` + key) ยังมีในโค้ดเพื่อให้เทสต์เดิมรัน:
`source_registry.layout = 'CANONICAL'` (ค่า default), `dbo.non_sap_target_old7` / `dbo.sap_target_old7`, `approval.approval_snapshot` (7 คอลัมน์),
ฟังก์ชัน `_close_changed/_insert_new/_delete_detect/_close_all` ใน `unified_load.py` (hash คนละสูตร: ใช้ 4 คอลัมน์), และเส้นทาง `scan_load.py` / `snapshot.py` / `dbo.hr_position_target`
ที่ **อ่าน source สดโดยตรง** (ไม่ผ่าน snapshot-on-send) ไม่มี source ใดที่ active ใช้เส้นทางนี้. `HR_POSITION` เป็น source ทดสอบที่เลิกใช้ (`active=0`, rule ปิดทั้งหมด).
ถ้า CANONICAL กับ WIDE active ปนกันในระบบเดียว monthly snapshot จะ `BLOCKED`
