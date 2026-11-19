# Unified — คู่มือปฏิบัติการ merge / snapshot / log / freshness

> ครอบคลุมงานวันที่ 1 ของเดือน (`scan_unified.py`): merge การ์ดที่ APPROVED เข้าตารางปลายทาง ปิดบริษัท และถ่าย snapshot รายเดือน
> layout ที่ใช้จริงคือ **WIDE** (ตารางปลายทางมีคอลัมน์เหมือน `hr`) รายละเอียดโครงสร้างดู `wide_layout.md` ภาพ snapshot ตอนส่งการ์ดดู `design_approval_snapshot.md` คำอธิบาย log ดู `log_flow.md` / `log_logic_detail.md`
> โค้ด: `src/scan_unified.py`, `src/unified_load.py`, `src/wide_merge.py`, `src/snapshot_unified.py`, `src/wide_layout.py`, `src/target_systems.py`

---

## ภาพรวม

```
วันที่ 25  send_monthly -> send_card -> clone_on_send: ภาพของ hr view -> approval_snapshot_<non_sap|sap> + header(row_count)
                                       approval_status = PENDING (card_version, event_id ต่อผู้รับ)
ผู้อนุมัติ  callback -> approval_status = APPROVED / REJECTED
วันที่ 1   scan_unified --cycle YYYY-MM
   1) เลือก APPROVED ของ cycle ที่ยังไม่ LOADED (ล่าสุดต่อ source+company; ที่เหลือ SUPERSEDED)
   2) merge_one ต่อ (source, company) จาก snapshot ของ card_version ที่ APPROVED  -> dbo.non_sap_target / dbo.sap_target
        + ops.source_load_status (freshness) + approval.scan_load_log (log)
   3) run_closures: บริษัทที่ routing_rule.closed_from_cycle <= cycle  -> ทุกแถว ACTIVE กลายเป็น DELETED (CLOSED)
   4) snapshot_all: dbo.NON_SAP_<yyyyMM> / dbo.SAP_<yyyyMM>   (ข้ามถ้า 2) หรือ 3) มี FAILED)
```

| ส่วน | ไฟล์ / object | หน้าที่ |
|---|---|---|
| scan รายเดือน | `src/scan_unified.py` | รวม 1)-4) ด้านบน (scheduler เรียกตัวนี้) |
| merge engine | `src/unified_load.py` (`merge_one`, `merge_all`, `run_closures`) + `src/wide_merge.py` | SCD2 merge จาก snapshot เข้า target |
| snapshot รายเดือน | `src/snapshot_unified.py` (`snapshot`, `snapshot_all`) | freeze `is_active = 1` ของ target |
| snapshot ตอนส่งการ์ด | `src/snapshot_source.py`, `approval.approval_snapshot_header` + `approval_snapshot_<non_sap\|sap>` | ภาพที่ผู้อนุมัติเห็น (merge อ่านจากนี่) |
| target (ปัจจุบัน) | `dbo.non_sap_target`, `dbo.sap_target` | SCD type 2 แยกกันด้วย `source_key` |
| freshness | `ops.source_load_status`, `ops.v_source_freshness` | สถานะล่าสุดต่อ (source, company) |
| SLA | `ops.v_source_sla_history` | รายรอบจาก `scan_load_log` |
| log | `approval.scan_load_log` | 1 แถวต่อ merge / closure / snapshot |

> ไม่มี `cancel_unified.py` และไม่มี flow ยกเลิกหลังอนุมัติแล้ว (`approval_status.status` มี 4 ค่า: PENDING, APPROVED, REJECTED, EXPIRED)

### Legacy (CANONICAL, only used by old tests)

เส้นทางเดิมแบบ 7 คอลัมน์ + `attributes_json` (`source_registry.layout = 'CANONICAL'`) ยังอยู่ในโค้ดของ `unified_load.py` / `snapshot_unified.py` เพื่อให้เทสต์เดิมรันต่อได้
ตารางของมันคือ `dbo.non_sap_target_old7`, `dbo.sap_target_old7`, `approval.approval_snapshot` ไม่มี source active ใช้ (`HR_POSITION` เลิกใช้แล้ว: registry `active = 0`, rule ปิดทั้งหมด)
`scan_load.py`, `snapshot.py`, `hr_position_target` และ task `ApprovalScanLoadMonthly` เป็นของเดิมที่เลิกใช้ คู่มือนี้ไม่กล่าวถึงต่อ

---

## 0. Scan รายเดือน — `scan_unified.py`

### 0.1 ขั้นตอน

| ขั้น | ทำอะไร |
|---|---|
| 1. เลือกการ์ด | `approval_status` ของ `cycle_id` ที่ `status = 'APPROVED'`, `responded_at IS NOT NULL`, `responded_at < cutoff` (default cutoff = เวลาปัจจุบัน ICT; ตั้งได้ด้วย `--cutoff`) ข้ามแถวที่ `load_status` เป็น `LOADED`, `SUPERSEDED` หรือ `SKIPPED_OLDER_CYCLE` แถวที่ `load_status` เป็น NULL / `FAILED` / `SKIPPED_EMPTY_SOURCE` ถูกเลือกอีกครั้ง |
| 2. ล่าสุดต่อคู่ | จัดกลุ่มตาม `(source_key, routing_value)` ชนะ = `responded_at` ล่าสุด (เท่ากันใช้ `card_version` สูงกว่า) ที่เหลือถูก mark `load_status = 'SUPERSEDED'` (ปกติไม่เกิดเพราะมี unique index `UX_status_one_card_per_company` 1 บริษัท = 1 การ์ด/รอบ) |
| 3. merge | `merge_one(source_key, company, cycle, request_id, card_version, source_system)` ต่อคู่ โดย `card_version` = ใบที่ APPROVED และ `source_system` = ที่ประทับใน `approval_status` ตอนส่งการ์ด (เลือกตาราง target) |
| 4. mark | ผล `LOADED` → `load_status = 'LOADED'` (+ `loaded_at`) · `SKIPPED_EMPTY_SOURCE` → `'SKIPPED_EMPTY_SOURCE'` · `REJECTED_OLDER_CYCLE` → `'SKIPPED_OLDER_CYCLE'` (สถานะสุดท้าย ไม่ตั้ง `any_fail`) · ผลอื่นทั้งหมด (NO_CONFIG, FAILED_*) → `'FAILED'` และ `any_fail = true` ไม่หยุดทั้งรอบ ทำคู่ถัดไปต่อ |
| 5. closures | `run_closures(cycle)` ถ้ามีผล `FAILED*` → `any_fail = true` |
| 6. snapshot | `snapshot_all(cycle)` (ไม่ force ไม่ overwrite) ถ้า `any_fail` จะข้ามและรายงาน `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` (เฉพาะใน output JSON ไม่เขียน `scan_load_log`) |

`--dry-run`: ไม่ mark `load_status`, ไม่รัน closures, ไม่ snapshot และ merge ทำถึงแค่ขั้นตรวจ (ผล `DRY_RUN`) อย่างไรก็ตาม `merge_one` ยังเขียน `scan_load_log` เมื่อ guard ล้ม (NO_CONFIG, FAILED_*, REJECTED_OLDER_CYCLE) และเมื่อ snapshot ว่าง (`SKIPPED_EMPTY_SOURCE` ที่ commit ทั้ง log และ `ops.source_load_status`) จึงไม่ใช่ read-only 100% ส่วนการเลือกการ์ด (ขั้น 2) mark `SUPERSEDED` ทันทีแม้เป็น dry-run

`--no-snapshot`: ข้ามขั้น 6

### 0.2 Exit code

| code | ความหมาย |
|---|---|
| 0 | ทุกอย่างผ่าน (หรือ `--no-snapshot` / `--dry-run` ที่ไม่มี fail) |
| 1 | `any_fail`: merge ของการ์ดใดได้ผลอื่นนอกจาก `LOADED` / `SKIPPED_EMPTY_SOURCE` / `REJECTED_OLDER_CYCLE` (NO_CONFIG, FAILED_*) หรือ closure ใดได้ผล `FAILED*` · หรือ snapshot ระบบใดระบบหนึ่ง `SNAPSHOT_FAILED` |
| 2 | merge/closure ผ่านหมด แต่ snapshot ระบบใดระบบหนึ่ง `SNAPSHOT_BLOCKED` (ข้อมูลยังไม่ครบ) |

ลำดับความรุนแรงเมื่อมีหลายระบบ: 1 (FAILED) > 2 (BLOCKED) > 0

### 0.3 cycle ที่ scheduler ใช้

task `ApprovalUnifiedMonthly` เรียก `scheduler/run_monthly_unified.ps1` โดยไม่ส่ง `-Cycle` wrapper จึงใช้ **เดือนก่อนหน้า** ของเครื่อง ณ เวลารันเป็น cycle
(รัน 1 ธ.ค. → cycle `2026-11`) เพราะการ์ดที่ส่งวันที่ 25 (`send_monthly`) มี `cycle_id` = เดือนที่ส่ง รันซ่อมรอบอื่นด้วย `-Cycle YYYY-MM`
(เดิม wrapper ใช้เดือนปัจจุบัน ทำให้วันที่ 1 สแกน cycle ที่ยังไม่มีการ์ด แก้แล้ว)

---

## 1. Merge — `unified_load.py`

### 1.1 โหมด

| โหมด | CLI | หมายเหตุ |
|---|---|---|
| ต่อคู่ | `--source-key S --company C --cycle YYYY-MM [--dry-run]` | ใช้ `card_version = 1` เสมอ (ไม่มี option เลือก version) ไม่ update `approval_status.load_status` ใช้เพื่อ debug |
| ทุกคู่ | `--all --cycle YYYY-MM [--system NON_SAP\|SAP] [--dry-run]` | merge ทุก (source, company) ที่ rule + registry active และยังไม่ CLOSED ด้วย `card_version = 1` ไม่ผ่านการอนุมัติ ใช้เพื่อ debug |
| ปิดบริษัท | `--closures --cycle YYYY-MM [--system ...]` | ปิดบริษัทที่ถึงรอบปิด (หัวข้อ 1.6) |

exit code ของโหมด `--all` / `--closures`: 1 ถ้ามีผล `FAILED*` หรือ `NO_CONFIG` ในลิสต์ ส่วนโหมดต่อคู่ exit 0 เสมอ (ดูผลใน JSON ที่พิมพ์)

### 1.2 ลำดับใน `merge_one` (transaction เดียว)

```
1. อ่าน config       source_registry (active) + routing_rule (active) ไม่มี = NO_CONFIG
2. เลือกตาราง        ระบบ = source_system ที่ส่งมา หรือ routing_rule.source_system หรือ source_registry.source_system
                     WIDE: อ่านคอลัมน์ข้อมูลจากตาราง snapshot และเช็คว่า snapshot กับ target คอลัมน์ตรงกัน ไม่ตรง = NO_CONFIG (error_message บอกคอลัมน์ที่ต่าง)
3. applock           sp_getapplock "NSMERGE_<source>_<company>" (timeout 10 วินาที) ขอไม่ได้ = FAILED_LOCK
4. cycle guard       cycle < ops.source_load_status.last_cycle_id = REJECTED_OLDER_CYCLE (ข้ามเมื่อเป็น closing run)
5. หา header         ไม่มี header ของ card_version นี้ = FAILED_NO_SNAPSHOT
6. นับแถวจริง        ≠ header.row_count = FAILED_SNAPSHOT_INCOMPLETE
7. DQ                business_key / company_code เป็น NULL หรือ business_key ซ้ำ = FAILED_DQ
8. ว่าง              0 แถว = SKIPPED_EMPTY_SOURCE (target ไม่ถูกแตะ, upsert freshness, เขียน log, commit)
9. delete threshold  ดูหัวข้อ 1.3 = FAILED_DELETE_THRESHOLD
10. merge 3 steps    close_changed -> insert_new -> delete_detect (หัวข้อ 1.4)
11. freshness + log  upsert ops.source_load_status, insert scan_load_log, commit
```

- ข้อ 3-9 ที่ไม่ผ่านจะ rollback แล้วเขียน `scan_load_log` (และ `ops.source_load_status` สำหรับ `FAILED_*`; ดูหัวข้อ 2.1)
- exception ใดๆ = rollback + `FAILED_EXCEPTION` (`error_message` เก็บเฉพาะชื่อ exception class และ SQLSTATE เช่น `ProgrammingError (SQLSTATE 42S22)` ไม่มีค่าข้อมูล HR และไม่มีข้อความ SQL)
- ข้อ 5-9 ไม่ทำในโหมด closing (ปิดบริษัทไม่อ่าน snapshot)
- `post_snapshot = 1` ใน log = มีตาราง snapshot รายเดือนของ cycle นี้อยู่แล้วตอน merge (approve/merge มาช้ากว่าภาพสิ้นเดือน ควร snapshot ใหม่ด้วย `--overwrite`)

### 1.3 Delete threshold

คำนวณจำนวนแถว ACTIVE ใน target ของ (source, company) ที่ไม่อยู่ใน snapshot (`del_count`) เทียบกับ `active_before` (จำนวนแถว `is_active = 1` และ `row_state = 'ACTIVE'`)

```
FAILED_DELETE_THRESHOLD  เมื่อ  active_before > 0  AND  del_count > SCAN_DELETE_MIN  AND  del_count > pct * active_before
pct = source_registry.delete_threshold_pct / 100   (ถ้าตั้งไว้และไม่เป็น 0)  ไม่เช่นนั้น SCAN_DELETE_PCT
```

| ตัวแปร | default |
|---|---|
| `SCAN_DELETE_PCT` | 0.20 |
| `SCAN_DELETE_MIN` | 10 (ต้องมากกว่า 10 แถวจึงเข้าเกณฑ์ เทียบแบบ `>` ทั้งคู่) |

closing run ข้าม threshold นี้ (ตั้งใจลบทั้งบริษัท)

### 1.4 MERGE 3 step (set-based, ทุกคำสั่งกรอง `source_key` + `company_code`)

| step (`wide_merge.py`) | ทำกับ | ผล |
|---|---|---|
| `close_changed` | แถว `is_active = 1` ที่ `row_hash` ต่างจาก snapshot หรือเป็น `row_state = 'DELETED'` แต่กลับมาอยู่ใน snapshot | ปิดเวอร์ชัน `is_active = 0, valid_to = เวลา merge` (นับเป็น `updated_count`) |
| `insert_new` | key ที่ไม่มีแถว active เหลือ (ใหม่ / เพิ่งปิด / กลับมาจาก DELETED) | insert `is_active = 1, row_state = 'ACTIVE'` (`inserted_count`) |
| `delete_detect` | แถว ACTIVE ใน target ที่ไม่อยู่ใน snapshot | ปิดแถวเดิม + insert แถวใหม่ `row_state = 'DELETED'`, `deleted_at` (`deleted_count`) แถวไม่ถูกลบจริง |

- `nochange_count = max(src_count - inserted_count, 0)`
- `row_hash` = SHA2_256 ของทุกคอลัมน์ข้อมูลตามลำดับคอลัมน์ NULL แทนด้วย `<NULL>` คั่นด้วย `NCHAR(31)` แบ่งเป็นก้อนละ 100 คอลัมน์ (ข้อจำกัด `CONCAT` 254 อาร์กิวเมนต์) แต่ละก้อนขึ้นต้นด้วย `CONVERT(NVARCHAR(MAX), N'')` โหลดข้อมูลเดิมซ้ำจึงได้ hash เดิม = ไม่เปลี่ยน
- index `UQ_non_sap_target_active` / `UQ_sap_target_active` (`source_key, company_code, business_key` WHERE `is_active = 1`) บังคับว่า 1 record มีเวอร์ชัน active ได้แถวเดียว
- ผ่านแล้ว `ops.source_load_status` ถูก upsert (`last_cycle_id` ไม่ถอยหลัง)

### 1.5 กันข้อมูลข้าม source ปนกัน

ทุก query ใน merge มี `source_key = ? AND company_code = ?` และ join ด้วย collation `Latin1_General_100_CS_AS` merge ของ source หนึ่งไม่แตะแถวของ source อื่นแม้เป็นบริษัทเดียวกัน SAP หลายบริษัทเป็นหลาย source (`SAP_<code>`) ที่ลงตาราง `dbo.sap_target` เดียวกัน

### 1.6 Closure (ปิดบริษัท)

- เงื่อนไขเลือกคู่: rule + registry active, `routing_rule.closed_from_cycle IS NOT NULL AND closed_from_cycle <= cycle`, และ `ops.source_load_status.last_result` ไม่ใช่ `CLOSED`
- `merge_one(is_closing_run=True)`: ทุกแถว ACTIVE กลายเป็น `DELETED` (ปิดแถวเดิม + insert แถว DELETED) ข้าม cycle guard, DQ, delete threshold ผลคือ `CLOSED` (`deleted_count` = จำนวนแถวที่ปิด, `source_count = 0`)
- รอบปิดที่พลาดถูกตามเก็บในรอบถัดไป (เงื่อนไข `<=`) งานปิดทำเฉพาะ rule ที่ยัง active อยู่ จึงห้ามตั้ง `Active = No` ก่อนผล `CLOSED`
- `send_monthly` ข้ามบริษัทที่ `closed_from_cycle <= cycle`
- ตั้งค่า: `UPDATE approval.routing_rule SET closed_from_cycle = 'YYYY-MM' WHERE source_key = 'S' AND routing_value = 'C'` (ไม่มีช่องใน SharePoint List) ขั้นตอนเต็มดู `wide_layout.md` หัวข้อ 11

---

## 2. Freshness & SLA

### 2.1 `ops.source_load_status` (1 แถวต่อ (source_key, company_code))

คอลัมน์: `last_cycle_id`, `last_result`, `last_loaded_at`, `last_attempt_at`, `source_as_of`, `active_rows` (เวลาเป็น ICT)

| ผลของ merge | เขียน `ops.source_load_status` อย่างไร |
|---|---|
| `LOADED`, `SKIPPED_EMPTY_SOURCE`, `CLOSED` | upsert ครบ: `last_cycle_id` (ไม่ถอยหลัง), `last_result`, `last_loaded_at = last_attempt_at = เวลา merge`, `source_as_of`, `active_rows` |
| `FAILED_LOCK`, `FAILED_NO_SNAPSHOT`, `FAILED_SNAPSHOT_INCOMPLETE`, `FAILED_DQ`, `FAILED_DELETE_THRESHOLD` | upsert เฉพาะ `last_result` + `last_attempt_at` (สร้างแถวถ้ายังไม่มี) ไม่แตะ `last_loaded_at`, `source_as_of`, `active_rows`, `last_cycle_id` |
| `FAILED_EXCEPTION` | update เฉพาะ `last_result` + `last_attempt_at` ของแถวที่มีอยู่แล้ว (ไม่สร้างแถวใหม่) |
| `NO_CONFIG`, `REJECTED_OLDER_CYCLE` | ไม่เขียน (เขียนแค่ `scan_load_log`) |

`source_as_of` ของการ merge = `MAX(source_as_of)` ของ snapshot = `_load_at` ล่าสุดใน `hr` ณ ตอนถ่ายภาพ

### 2.2 `ops.v_source_freshness`

แถวต่อ (rule active × registry active) **ทั้ง NON_SAP และ SAP** (ไม่มีตัวกรองระบบ) มีคอลัมน์ `source_system = COALESCE(routing_rule.source_system, source_registry.source_system)` ให้กรองเอง (migration: `sql/migrate_freshness_all_systems.sql`, ติดตั้งใหม่ใช้ `sql/ops_freshness.sql`) `days_since_fresh = DATEDIFF(DAY, COALESCE(source_as_of, last_loaded_at), now)`

| `freshness_flag` | เงื่อนไข (ตามลำดับ) |
|---|---|
| `NEVER_LOADED` | ไม่มีแถวใน `ops.source_load_status` |
| `CLOSED` | `last_result = 'CLOSED'` |
| `FAILING` | `last_result` ไม่ใช่ `LOADED` / `SKIPPED_EMPTY_SOURCE` / `CLOSED` (เช่น `FAILED_*`) |
| `STALE` | `days_since_fresh > expected_refresh_days + grace_days` (default 30 + 0, ตั้งใน `source_registry`) |
| `OK` | นอกนั้น |

`FAILING` หายเมื่อ merge ครั้งถัดไปของคู่นั้นสำเร็จ (`last_result` ถูกทับ)

### 2.3 `ops.v_source_sla_history`

แถวจาก `scan_load_log` ที่ `result NOT LIKE 'SNAPSHOT%'`, `dry_run = 0`, `source_key IS NOT NULL`
`days_over_sla = DATEDIFF(DAY, วันแรกของ cycle, finished_at) - expected_refresh_days` ค่าบวก = ช้ากว่ากำหนด

---

## 3. Snapshot รายเดือน — `snapshot_unified.py`

freeze แถว `is_active = 1` ของตาราง target ของระบบนั้น (รวมแถว tombstone `row_state = 'DELETED'`) เป็นตาราง `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>` (schema ตาม `SNAPSHOT_SCHEMA` default `dbo`) คอลัมน์ = คอลัมน์ของ target ทั้งหมดยกเว้น `row_sk` + `snapshot_cycle`, `snapshot_taken_at` และ PK `(source_key, company_code, business_key)`

### 3.1 ลำดับใน `snapshot(cycle, system)`

| ขั้น | ทำอะไร | ผล |
|---|---|---|
| 0 | ระบบนี้มี source `WIDE` และ `CANONICAL` active ปนกัน | log + คืน `SNAPSHOT_BLOCKED` (reason `mixed_layouts`, exit 2) |
| 1 | applock `<NON_SAP\|SAP>_SNAPSHOT_<yyyyMM>` (session, timeout 5 วินาที) ขอไม่ได้ | `SNAPSHOT_FAILED` (exit 1, ไม่เขียน log) |
| 2 | ตาราง `<name>` มีอยู่แล้วและไม่ใช้ `--overwrite` | log `SNAPSHOT_SKIPPED` (exit 0) |
| 3 | guard ความครบ (หัวข้อ 3.2) ไม่ผ่านและไม่ใช้ `--force` | log `SNAPSHOT_BLOCKED` + `blocked=...` (exit 2) |
| 4 | `SELECT ... INTO <name>__tmp` ของแถว `is_active = 1` ใต้ SNAPSHOT isolation (ถ้า DB ตั้งไม่ได้จะถอยเป็น READ COMMITTED) | |
| 5 | เพิ่ม PK ล้ม | drop tmp, log `SNAPSHOT_FAILED` (exit 1) |
| 6 | swap ใน transaction เดียว: drop ตารางเดิม, `sp_rename` tmp เป็นชื่อจริง, log `SNAPSHOT` | exit 0 |

- ระบบที่ไม่มี rule active เลย (ทุกบริษัทปิด/closed) ยังถูก snapshot จาก target WIDE (ถ้าไม่มี source CANONICAL active และตาราง target WIDE มีอยู่) ไม่ถอยไปตารางเดิมแล้วได้ภาพว่าง
- `snapshot_all`: NON_SAP ถูกทำเสมอ SAP ทำเมื่อมี rule SAP active อย่างน้อย 1 ราย **หรือ** `dbo.sap_target` ยังมีแถว `is_active = 1` (เช่น ทุกบริษัท SAP ถูกปิด/switch off ตารางยังเก็บแถวไว้ เดือนนั้นจึงยังได้ภาพ) คืน `SNAPSHOT_NOT_APPLICABLE` (exit 0, ไม่เขียน log) เฉพาะเมื่อไม่มีทั้ง rule active และแถว active (deployment ที่ไม่เคยมีข้อมูล SAP) `--system SAP` สั่งทำตรงได้เสมอ
- log ของ `SNAPSHOT*`: `company_code` และ `source_key` เป็น NULL, `request_id` = ชื่อตาราง, `active_before` = จำนวนแถว `is_active = 1` ของ target, `inserted_count` = จำนวนแถวใน snapshot, `error_message` ต่อกันด้วย ` | ` จาก `FORCED`, `blocked=...`, `count_mismatch target_active=N snapshot=M`, ข้อความ error

### 3.2 Guard ความครบ (ต่อ (source, company))

คู่ที่คาดหวัง = rule + registry active ของระบบนั้น ลบคู่ที่ปิดสำเร็จแล้ว (`closed_from_cycle < cycle` และ `last_result = 'CLOSED'`)
ผลล่าสุด = แถว `scan_load_log` ล่าสุด (`log_id` สูงสุด) ของ (cycle, source, company) ที่ไม่ใช่ `SNAPSHOT*`, ไม่ใช่ `SUPERSEDED`, `dry_run = 0`

| ผลล่าสุด | จัดกลุ่ม |
|---|---|
| `LOADED`, `CLOSED`, `REJECTED_OLDER_CYCLE` | ผ่าน (`REJECTED_OLDER_CYCLE` = โหลดรอบที่ใหม่กว่าไปแล้ว ไม่มีอะไรของรอบนี้ต้องโหลดอีก) |
| `SKIPPED_EMPTY_SOURCE` และผลล่าสุดของรอบก่อนหน้า (ที่เป็น LOADED / SKIPPED_EMPTY_SOURCE / CLOSED) **ไม่ใช่** `LOADED` | ผ่าน (เคยว่างอยู่แล้ว) |
| `SKIPPED_EMPTY_SOURCE` และรอบก่อนหน้าเป็น `LOADED` | **กลุ่ม C** เคยมีข้อมูลแต่รอบนี้ว่าง ต้องยืนยันด้วยคน (`--force`) |
| `NO_CONFIG` หรือ `FAILED*` | **กลุ่ม B** โหลดไม่สำเร็จ แก้สาเหตุแล้ว merge ใหม่ |
| ไม่มีผลเลย หรือผลอื่น | **กลุ่ม A** ยังไม่มีผล scan (ตามให้ผู้อนุมัติกด / ตรวจว่าการ์ดถูกส่ง) |

### 3.3 Exit code ของ `snapshot_unified.py`

| result | exit |
|---|---|
| `SNAPSHOT`, `SNAPSHOT_SKIPPED`, `SNAPSHOT_NOT_APPLICABLE` | 0 |
| `SNAPSHOT_BLOCKED` | 2 |
| `SNAPSHOT_FAILED` | 1 |

`--system`: ทำเฉพาะระบบนั้น (default ทุกระบบที่มีบริษัท active) `--overwrite`: ถ่ายใหม่ทับตารางเดิม `--force`: ข้าม guard (บันทึก `FORCED` ใน log)

---

## 4. ตาราง target: `dbo.non_sap_target` / `dbo.sap_target`

1 แถว = 1 เวอร์ชันของ 1 record (`row_sk` ใหม่ทุกเวอร์ชัน)

| กลุ่ม | คอลัมน์ | ความหมาย |
|---|---|---|
| key | `source_key`, `company_code`, `business_key` | source / บริษัท / รหัส record (ค่าจาก `source_registry.id_col`) collation `Latin1_General_100_CS_AS` |
| ข้อมูล | คอลัมน์ของ `hr` ทั้งหมดยกเว้น `company_code`, `_log_id`, `_load_at` | NON_SAP 69 คอลัมน์ / SAP 312 คอลัมน์ |
| version | `row_hash`, `valid_from`, `valid_to`, `is_active`, `row_state` | `row_state` = `ACTIVE` / `DELETED` เท่านั้น เวอร์ชันปัจจุบัน = `is_active = 1` (`valid_to` NULL) |
| lineage | `source_system`, `cycle_id`, `request_id`, `load_batch_key`, `loaded_at`, `source_as_of`, `deleted_at` | `load_batch_key` = `cycle:source:company`, `source_as_of` = `_load_at` ของ `hr` |

ตัวอย่าง query

```sql
-- เวอร์ชันปัจจุบันของบริษัทหนึ่ง (รวมแถว DELETED)
SELECT source_key, company_code, business_key, is_active, row_state, cycle_id, loaded_at
FROM dbo.sap_target
WHERE source_key = 'SAP_0250' AND is_active = 1
ORDER BY business_key;

-- ประวัติของ record เดียว
SELECT row_sk, valid_from, valid_to, is_active, row_state, cycle_id, request_id
FROM dbo.sap_target
WHERE source_key = 'SAP_0250' AND business_key = '00001234'
ORDER BY row_sk;
```

---

## 5. `approval.scan_load_log`

merge / closure / snapshot เขียนลงตารางเดียวกัน (INSERT อย่างเดียว) คอลัมน์ทั้งหมดและความหมายดู `log_logic_detail.md` หัวข้อ 3

### 5.1 ค่า `result` (CHECK `CK_scan_load_log_result`)

| result | ผู้เขียน | ความหมาย |
|---|---|---|
| `LOADED` | merge | merge สำเร็จ |
| `CLOSED` | closure | ปิดบริษัท (ทุกแถว ACTIVE → DELETED) |
| `SKIPPED_EMPTY_SOURCE` | merge | snapshot ว่าง ไม่แตะ target |
| `REJECTED_OLDER_CYCLE` | merge | cycle เก่ากว่า `last_cycle_id` |
| `NO_CONFIG` | merge | ไม่มี registry/rule active หรือ snapshot/target คอลัมน์ไม่ตรงกัน (`error_message` บอกสาเหตุ) |
| `FAILED_NO_SNAPSHOT` | merge | ไม่มี header ของ `card_version` ที่อนุมัติ |
| `FAILED_SNAPSHOT_INCOMPLETE` | merge | จำนวนแถวจริง ≠ `header.row_count` |
| `FAILED_DQ` | merge | `business_key` / `company_code` NULL หรือ `business_key` ซ้ำ |
| `FAILED_DELETE_THRESHOLD` | merge | จะลบเกินเกณฑ์ |
| `FAILED_LOCK` | merge | ขอ applock ไม่ได้ |
| `FAILED_EXCEPTION` | merge | exception (`error_message` = ชื่อ class [+ SQLSTATE]) |
| `SNAPSHOT`, `SNAPSHOT_SKIPPED`, `SNAPSHOT_BLOCKED`, `SNAPSHOT_FAILED` | snapshot รายเดือน | ผลของ `snapshot_unified.py` |

CHECK อนุญาตค่าข้างต้นและ pattern `FAILED[_]%` `DRY_RUN` ไม่ถูกเขียนลง log

### 5.2 ค่า `approval_status.load_status`

`LOADED`, `SUPERSEDED`, `SKIPPED_EMPTY_SOURCE`, `SKIPPED_OLDER_CYCLE`, `FAILED` (หรือ NULL = ยังไม่ผ่านการโหลด) เขียนโดย `scan_unified`

---

## 6. วิธีดู log

### 6.1 สคริปต์ใน `run/` (PowerShell)

```powershell
.\run\show-log.ps1 -Filter SAP_          # scan_load_log (merge/closure), snapshot ล่าสุด 10 แถว, SLA, freshness (prefix ของ source_key)
.\run\status.ps1 -Limit 30               # สถานะการ์ดล่าสุด
py run\_show_request.py SAP_0250:0250 2027-01   # ประวัติเต็ม 1 request (approval_status + approval_log + scan_load_log)
```
(`show-log.ps1` และ `_show_request.py` เขียนผลลง `_show_log_out.txt` / `_show_request_out.txt` ที่ root ด้วย; `show-log.ps1` default filter คือ `DEMO_`)

### 6.2 SQL

```sql
-- merge / closure ของรอบหนึ่ง
SELECT log_id, cycle_id, source_key, company_code, result,
       source_count, active_before, inserted_count, updated_count, deleted_count, nochange_count,
       post_snapshot, error_message, finished_at
FROM approval.scan_load_log
WHERE cycle_id = '2027-01' AND result NOT LIKE 'SNAPSHOT%'
ORDER BY log_id;

-- snapshot รายเดือน
SELECT log_id, cycle_id, result, request_id AS snapshot_table,
       active_before AS target_active, inserted_count AS snapshot_rows, error_message, finished_at
FROM approval.scan_load_log
WHERE result LIKE 'SNAPSHOT%'
ORDER BY log_id DESC;

-- การ์ด APPROVED ที่ยังไม่ LOADED ของรอบ
SELECT source_key, routing_value, request_id, card_version, responded_at, load_status
FROM approval.approval_status
WHERE cycle_id = '2027-01' AND status = 'APPROVED' AND (load_status IS NULL OR load_status <> 'LOADED');

-- ความสดของทุกคู่ (NON_SAP + SAP, กรองด้วย source_system ได้) และสถานะล่าสุดของทุกคู่
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag, source_key, company_code;
SELECT * FROM ops.source_load_status ORDER BY source_key, company_code;

-- โหลดช้ากว่า SLA
SELECT * FROM ops.v_source_sla_history WHERE days_over_sla > 0 ORDER BY days_over_sla DESC;

-- snapshot รายเดือน
SELECT COUNT(*) FROM dbo.NON_SAP_202701;
```

### 6.3 ไฟล์ log ของ scheduler

`scheduler\logs\` เขียนโดย wrapper ใน `scheduler\`: `unified_scan_<cycle>_<timestamp>.log` (scan_unified), `sync_config_<timestamp>.log`, `send_monthly_<timestamp>.log`, `expire_<timestamp>.log`, `retention_<timestamp>.log`

---

## 7. รันเอง

```powershell
# flow หลักวันที่ 1 (เหมือนที่ scheduler ทำ)
py src\scan_unified.py --cycle 2027-01
py src\scan_unified.py --cycle 2027-01 --dry-run
py src\scan_unified.py --cycle 2027-01 --no-snapshot
py src\scan_unified.py --cycle 2027-01 --cutoff 2027-01-01T00:00:00+07:00

# เรียก engine ตรง (debug, card_version = 1)
py src\unified_load.py --source-key SAP_0250 --company 0250 --cycle 2027-01
py src\unified_load.py --all --cycle 2027-01 --system SAP
py src\unified_load.py --closures --cycle 2027-01

# snapshot รายเดือน
py src\snapshot_unified.py --cycle 2027-01                    # ทุกระบบที่มีบริษัท active, ข้ามถ้ามีตารางแล้ว
py src\snapshot_unified.py --cycle 2027-01 --system NON_SAP
py src\snapshot_unified.py --cycle 2027-01 --overwrite        # ถ่ายใหม่ทับ (atomic swap)
py src\snapshot_unified.py --cycle 2027-01 --force            # ข้าม guard (ต้องมีคนยืนยัน)

# wrapper
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -Cycle 2027-01
.\run\unified.ps1 -All -Cycle 2027-01        # wrapper ของ unified_load.py (-SourceKey/-Company, -All, -Closures, -DryRun)
```

`run\snapshot.ps1`, `run\scan.ps1` เรียกสคริปต์เดิม (`snapshot.py`, `scan_load.py`) ซึ่งเป็น legacy ไม่ใช้กับ layout WIDE

### 7.1 Scheduler (`scheduler/register_tasks.ps1`)

| Task | เวลา | สคริปต์ |
|---|---|---|
| `ApprovalSyncConfigDaily` | ทุกวัน 05:30 | `sync_routing_from_sharepoint.py` |
| `ApprovalExpireResendDaily` | ทุกวัน 06:00 | `expire_and_resend.py` |
| `ApprovalSendMonthly` | วันที่ 25, 06:30 | `send_monthly.py` |
| `ApprovalUnifiedMonthly` | วันที่ 1, 03:00 | `scan_unified.py` (ผ่าน `run_monthly_unified.ps1`, ไม่ส่ง `--force` / `--overwrite`) |
| `ApprovalRetentionDaily` | ทุกวัน 04:00 | `retention_purge.py` |

`ApprovalScanLoadMonthly` และ `ApprovalEscalateAdminDaily` ถูกเลิกใช้ (ถอนเมื่อลงทะเบียนใหม่) escalate เลิกเพราะการ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว และใบ escalate (admin คนเดียว, `card_version`+1) ทำให้การ์ดของ owner เป็น `STALE_CARD`; `src/escalate_to_admin.py` เก็บไว้เป็น legacy ใช้มือเท่านั้น (รันจริงต้องใส่ `--i-know-this-is-legacy` ไม่งั้น `REFUSED` exit 2; `--dry-run` ใช้ได้)

---

## 8. Troubleshooting

### 8.1 ผล merge (`scan_load_log.result`)

| result | สาเหตุที่พบบ่อย | ตรวจ | แก้ |
|---|---|---|---|
| `NO_CONFIG` | registry/rule ถูกปิด หรือคอลัมน์ snapshot กับ target ไม่ตรงกัน | `error_message`; `source_registry.active`, `routing_rule.active` | เปิด rule / ปรับตารางให้คอลัมน์ตรง (`wide_layout.md` หัวข้อ 6) แล้วรัน merge ใหม่ |
| `FAILED_NO_SNAPSHOT` | ไม่มี header ของ `card_version` ที่ APPROVED (การ์ดเก่าก่อนมี snapshot, header ถูกลบ) | `approval.approval_snapshot_header` ของ (cycle, source, company, card_version) | ไม่มีการ fallback อ่าน `hr` สด ต้องให้ผู้ดูแลจัดการการ์ดใบนั้น (การ์ดที่ APPROVED แล้วส่งใหม่ด้วย `src/resubmit_card.py` ไม่ได้: รับเฉพาะ REJECTED/EXPIRED ผลคือ `NOT_RESUBMITTABLE`) |
| `FAILED_SNAPSHOT_INCOMPLETE` | จำนวนแถวจริงใน snapshot ไม่เท่า `header.row_count` (ข้อมูลภาพถูกแก้/ลบ) | `SELECT COUNT(*)` ของ `approval_snapshot_<system>` เทียบ header | เหมือน `FAILED_NO_SNAPSHOT` ภาพต้องไม่ถูกแก้หลังถ่าย |
| `FAILED_DQ` | key เป็น NULL หรือซ้ำใน snapshot | `error_message` (`N rows NULL key` / `duplicate business_key in snapshot`) | ตาราง snapshot WIDE มี `UNIQUE (snapshot_header_id, business_key)` และ `business_key NOT NULL` key ซ้ำ/NULL ใน `hr` จึงทำให้ clone ล้มตั้งแต่ตอนส่งการ์ด ผลนี้ใน merge เป็น guard สำรอง |
| `FAILED_DELETE_THRESHOLD` | แถวที่จะถูกมาร์ค DELETED เกินเกณฑ์ (หัวข้อ 1.3) | `error_message` (`delete N/M เกินเกณฑ์`) | ตรวจว่าการลบเป็นของจริง ถ้าใช่ ปรับ `source_registry.delete_threshold_pct` หรือ `SCAN_DELETE_PCT` / `SCAN_DELETE_MIN` แล้วรัน `scan_unified` ใหม่ (การ์ดยัง APPROVED, `load_status = 'FAILED'` จึงถูกเลือกอีกครั้ง) |
| `FAILED_LOCK` | merge ของคู่เดียวกันกำลังรัน | process อื่นที่รัน `merge_one` | รันใหม่เมื่อ process เดิมจบ |
| `FAILED_EXCEPTION` | error ระบบ/DB | `error_message` (ชื่อ class + SQLSTATE) และ log ของ scheduler | แก้สาเหตุแล้วรันใหม่ (transaction ถูก rollback แล้ว target ไม่เปลี่ยน) |
| `REJECTED_OLDER_CYCLE` | รัน cycle เก่ากว่า `ops.source_load_status.last_cycle_id` | `last_cycle_id` ของคู่ | ไม่บล็อกแล้ว: `load_status = 'SKIPPED_OLDER_CYCLE'` (สถานะสุดท้าย ไม่นับ fail ไม่ถูกหยิบซ้ำ snapshot ยังถ่าย exit ไม่เป็น 1) ไม่ต้องทำอะไร เว้นแต่ข้อมูลรอบเก่านั้นควรถูกโหลดจริง (ต้องแก้มือ) |
| `SKIPPED_EMPTY_SOURCE` | snapshot ว่าง (บริษัทไม่มีแถวใน `hr` ตอนส่ง) | `header.row_count = 0` | target ไม่ถูกแตะ ถ้าบริษัทเลิกใช้ ให้ปิดบริษัท (หัวข้อ 1.6) ถ้าไม่ตั้งใจ ต้องให้ HR โหลดข้อมูลแล้วส่งการ์ดใหม่ในรอบถัดไป |

หลังผล `FAILED*` ที่เกิดจาก `scan_unified`: `approval_status.load_status = 'FAILED'` และคู่นั้นจะถูกเลือกอีกครั้งเมื่อรัน `scan_unified` ใหม่

### 8.2 Snapshot รายเดือน

| อาการ | ความหมาย | ทำอะไร |
|---|---|---|
| `SNAPSHOT_BLOCKED` กลุ่ม A | คู่ยังไม่มีผล scan ข้อความแสดงสถานะการ์ดของทุกคู่ในวงเล็บ เช่น `[A] ไม่มีผล scan (สถานะการ์ดในวงเล็บ): SAP_0250/0250(REJECTED)` (สถานะ: `PENDING`, `REJECTED`, `EXPIRED`, `APPROVED` = อนุมัติแล้วแต่ยังไม่โหลด, `NO_CARD`) และบรรทัดแนะนำ | `PENDING`/`NO_CARD` รอ owner / ตรวจว่าการ์ดถูกส่ง; `APPROVED` รัน `scan_unified` ใหม่; `REJECTED`/`EXPIRED` ตรวจแก้ข้อมูลใน `hr` แล้วส่งการ์ดใหม่ด้วย `py src/resubmit_card.py --source-key K --routing-value C --cycle YYYY-MM` รอ approve แล้วรัน `scan_unified` ของรอบเดิมซ้ำ (หรือ `--force` ถ้าตั้งใจข้าม) ถ้า snapshot ของเดือนนั้นมีแล้วใช้ `snapshot_unified.py --overwrite` (ผลของ `run_guard()` มีคีย์ `group_a_card` = `{"source/company": status}`) |
| `SNAPSHOT_BLOCKED` กลุ่ม B | merge ของคู่ `NO_CONFIG` / `FAILED*` | แก้ตามตาราง 8.1 แล้ว merge ใหม่ |
| `SNAPSHOT_BLOCKED` กลุ่ม C | เคย LOADED แต่รอบนี้ว่าง | ยืนยันว่าตั้งใจ (บริษัทปิด/ไม่มีข้อมูล) แล้วรัน `--force` |
| `SNAPSHOT_BLOCKED` reason `mixed_layouts` | ระบบนี้มี source WIDE และ CANONICAL active พร้อมกัน | ปิด rule ของ source ฝั่ง CANONICAL (legacy) |
| `SNAPSHOT_SKIPPED` | ตาราง `<name>` มีอยู่แล้ว | ถ้า approve/merge มาทีหลัง (log มี `post_snapshot = 1`) ให้ `--overwrite` |
| `SNAPSHOT_FAILED` | applock ไม่ได้ หรือเพิ่ม PK ไม่ได้ | ดู stderr / `error_message` แล้วรันใหม่ |
| `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` (ใน JSON ของ `scan_unified`) | merge หรือ closure มี FAILED | แก้ตามตาราง 8.1 แล้วรัน `scan_unified` (การ์ดที่ `LOADED` แล้วถูกข้าม) หรือรัน `snapshot_unified.py` |

### 8.3 อื่นๆ

| อาการ | สาเหตุ / ทำอะไร |
|---|---|
| `freshness_flag = FAILING` | `last_result` เป็น `FAILED_*` ดู `scan_load_log` ของคู่นั้น สถานะหายเมื่อ merge สำเร็จ |
| `freshness_flag = STALE` | ไม่มีการโหลดสำเร็จใหม่เกิน `expected_refresh_days + grace_days` |
| `freshness_flag = NEVER_LOADED` | ยังไม่มีผล merge ของคู่นั้นใน `ops.source_load_status` |
| การ์ด APPROVED แล้วแต่ไม่ถูกโหลด | ตรวจ `approval_status.cycle_id` ตรงกับ `--cycle`, `responded_at < cutoff`, `load_status` ไม่ใช่ `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE` |
| บริษัทปิดแล้วแต่ยังเห็นแถว ACTIVE | ตรวจว่า `closed_from_cycle <= cycle`, rule ยัง `active = 1` ตอนรัน และผล `CLOSED` ใน `scan_load_log` |
| clone ล้มตอนส่งการ์ด (`send_monthly` ขึ้น `[FAIL]`) | view กับตาราง snapshot คอลัมน์ไม่ตรง / key ซ้ำหรือ NULL ใน `hr` / ไม่ได้เปิด snapshot isolation ดู `design_approval_snapshot.md` หัวข้อ 3 |

---

## ข้อสังเกตที่ควรตรวจกับโค้ด/การตั้งค่าจริง

1. (แก้แล้ว) cycle ของ `ApprovalUnifiedMonthly`: wrapper ใช้เดือนก่อนหน้าเมื่อไม่ส่ง `-Cycle` ให้ตรงกับการ์ดวันที่ 25 (ยังไม่ได้ทดสอบบน Windows Task Scheduler จริง)
2. (แก้แล้ว) `ops.v_source_freshness` ครอบคลุม SAP แล้ว
3. `--dry-run` ของ `scan_unified` / `unified_load` ไม่ใช่ read-only ทั้งหมด (หัวข้อ 0.1)
