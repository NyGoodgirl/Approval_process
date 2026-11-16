# Design: โหลดข้อมูลเข้า Target หลัง Approve (Scan วันที่ 1)

> concept = เก็บทุกเวอร์ชัน (versioned/history, append-only) + track การลบ (ไม่ใช้คำว่า SCD2)

---

## 0. ข้อกำหนด & ข้อจำกัด (อ่านก่อน)

**ข้อกำหนด (lock แล้ว):**
- **1 request = 1 company** (ตรงกับ 1 การ์ด = 1 company) — ทุก logic ตั้งบนสมมติฐานนี้
- **1 company มี APPROVED รอโหลดได้ไม่เกิน 1 request ต่อรอบ (cycle):**
  - company เดียวส่งได้หลาย request/เดือน แต่ที่ "รอโหลด" ในรอบเดียวกันต้องมีอันเดียว
  - ถ้า scan เจอ > 1 (company เดียว, cycle เดียว, APPROVED) → โหลดอันที่ **approve ล่าสุด**
    (responded_at มากสุด), อันอื่น → `load_status = SUPERSEDED` (ไม่โหลด กัน valid_from=valid_to ชนกัน)
- **cut-off:** วันที่ 1 เวลา **00:00 เวลาไทย (UTC+7)** → เก็บ/เทียบเป็นเวลาไทย (ICT) เทียบกับ `responded_at`, ใช้ strict `<`
- **scan รันทีละตัว (single instance)** — ห้ามรันซ้อน (prod แนะนำ `sp_getapplock` ต่อ company)

**ข้อจำกัด POC:**
- **Snapshot:** ข้อตกลงคือโหลด "ข้อมูล ณ **ตอนส่งการ์ด**" (= ที่ผู้อนุมัติเห็น) แต่ POC อ่าน **source สด**
  ตอนวันที่ 1 → ข้อมูลอาจไม่ตรงที่ approver เห็น. **แผน prod:** freeze snapshot ตอนส่งการ์ด
  ลง staging table ต่อ cycle แล้ว scan อ่านจาก staging (logic ไม่เปลี่ยน แค่เปลี่ยนที่อ่าน)
- **source ว่าง = บริษัทปิดจริง:** guard "source ว่าง -> หยุด" ทำให้บริษัทที่ปิดจริง (ไม่มีพนักงานแล้ว)
  **ไม่ถูกมาร์ค DELETED อัตโนมัติ** — ต้อง manual จัดการ
- **ตัวคั่น hash `|`:** ถ้าข้อมูลมี `|` อาจชนกัน (โอกาสต่ำสำหรับชื่อพนักงาน) — ยอมรับเป็นข้อจำกัด

---

## 1. ภาพรวม flow (ต่อ request = ต่อ company)

```
กด Approve → status = APPROVED (ยังไม่โหลด)
                     │  วันที่ 1 00:00 (+07)
                     ▼
  scan_load (ต่อ company, รันทีละตัว):
   -1. ถ้า company มี APPROVED รอโหลด > 1 request ในรอบ -> เลือก approve ล่าสุด,
       อันอื่น load_status=SUPERSEDED
   0. เช็ค idempotent จาก status: load_status=LOADED แล้ว -> ข้าม
   1. guard: source company ว่าง -> หยุด (SKIPPED_EMPTY_SOURCE)
   2. guard: key ซ้ำใน source -> หยุด (FAILED: DUPLICATE_KEY)
   3. เทียบ source vs target(is_active=1 ทุก row_state) ด้วย row_hash
   4. guard: delete เกินเกณฑ์ (>20% AND >10 แถว) -> FAILED รอคนตรวจ
   5. ทำ INSERT/UPDATE/DELETE/RE-APPEAR ใน 1 transaction
   6. อัปเดต status (load_batch_key, loaded_at, load_status=LOADED) ใน transaction เดียวกัน
   7. commit (target + status พร้อมกัน)
```

---

## 2. Business key = config (รายการคอลัมน์)

- business key = **(company_code, <id_col จาก config>)** · POC default id_col = `position_id`
- POC อ่าน id_col จาก `source_registry.id_col` (มีอยู่แล้ว) — key เดียว ตัวเดียวพอสำหรับ POC
  (รองรับหลายคอลัมน์ในอนาคตได้ แต่ POC นี้ fix 1 คอลัมน์ กัน over-engineer)

### source table ต้องรองรับ multi-company
- **source PK เปลี่ยนเป็น (company_code, position_id)** — เดิม PK = position_id เดี่ยว ซึ่ง
  (1) ไม่ตรงกับ key ฝั่ง target (2) เทส cross-company ไม่ได้ (3) position_id ซ้ำข้าม company ไม่ได้
- seed **อย่างน้อย 2 company** (1000, 2000) โดยมี position_id ซ้ำกันข้าม company สัก 1 ตัว
  → เทส "delete ของ company หนึ่งไม่ไปแตะ company อื่น" (ความปลอดภัยหลักของ delete detection)
- เพิ่ม index บน `company_code` (scan filter ด้วยคอลัมน์นี้ทุกรอบ)

---

## 3. Target table — `dbo.hr_position_target`

คอลัมน์ตรง source จริง (`dbo.hr_position`: position_id, employee_name, company_code, employee_status, effective_date)

| คอลัมน์ | ชนิด | ความหมาย |
|---|---|---|
| `row_sk` | BIGINT IDENTITY | surrogate key (atomic) |
| `company_code` | NVARCHAR | key part (= routing_value) |
| `position_id` | NVARCHAR | key part (= key_cols default) |
| `employee_name` | NVARCHAR | ข้อมูล |
| `employee_status` | NVARCHAR | ข้อมูล |
| `effective_date` | DATE | **วันที่ทางธุรกิจจาก source** (ไม่ใช่วันรอบโหลด) |
| `row_hash` | VARBINARY(32) | SHA2_256 คำนวณฝั่ง SQL — ตรวจเปลี่ยน |
| `valid_from` | DATE | **วันที่ของรอบโหลด** (= cycle-01) |
| `valid_to` | DATE | สิ้นสุดเวอร์ชัน (NULL = ปัจจุบัน) |
| `is_active` | BIT | เวอร์ชันล่าสุดของ key ไหม |
| `row_state` | NVARCHAR(16) | `ACTIVE` / `DELETED` |
| `cycle_id` | NVARCHAR | รอบที่โหลด |
| `request_id` | NVARCHAR | ผูก approval request |
| `load_batch_key` | NVARCHAR | `cycle:request:company` (idempotent + ย้อน) |
| `loaded_at` | DATETIME2 | เวลา job รันจริง |
| `deleted_at` | DATETIME2 | เวลาตรวจเจอว่าถูกลบ |

> **effective_date vs valid_from:** effective_date = วันทางธุรกิจจาก source (วันที่ตำแหน่งมีผล),
> valid_from = วันที่รอบโหลดนี้มีผลในระบบ versioning (cycle-01) — คนละความหมาย อย่าสับสน

### unique filtered index (สร้างจาก key_cols — POC fix (company_code, position_id))
```sql
CREATE UNIQUE INDEX UQ_target_active
  ON dbo.hr_position_target (company_code, position_id)
  WHERE is_active = 1;
```

---

## 4. นิยาม 2 แกน

- `is_active` = เวอร์ชันล่าสุดของ key ไหม (1=ล่าสุด, 0=ประวัติ)
- `row_state` = สถานะเวอร์ชันล่าสุด: ACTIVE (อยู่ใน source) / DELETED (หายจาก source)

| สถานะจริง | query |
|---|---|
| ใช้งานได้จริงตอนนี้ | `is_active=1 AND row_state='ACTIVE'` |
| ถูกลบไปแล้ว | `is_active=1 AND row_state='DELETED'` |
| ประวัติเก่า | `is_active=0` |

---

## 5. row_hash — คำนวณฝั่ง SQL ที่เดียว

```sql
row_hash = HASHBYTES('SHA2_256', CONCAT(
    COALESCE(LTRIM(RTRIM(employee_name)),   N'<NULL>'), N'|',
    COALESCE(LTRIM(RTRIM(employee_status)), N'<NULL>'), N'|',
    COALESCE(CONVERT(char(8), effective_date, 112), N'<NULL>')
))
```
- **COALESCE** (ไม่ใช่ ISNULL) — ISNULL ตัดความยาวตาม type อาร์กแรก (`<NULL>` โดน NVARCHAR(4) ตัดเหลือ `<NUL`)
- **TRIM ก่อน hash** — กัน `'Active'` vs `'Active '` → UPDATE ปลอม
- **date format 112** (YYYYMMDD) ตายตัว กัน locale
- คำนวณที่ **SQL ที่เดียว** ทั้ง source และ target (ไม่ให้ Python คนละสูตร)
- คอลัมน์ที่เข้า hash = **คอลัมน์ข้อมูล (ไม่ใช่ key)** — เลือกจาก config
- ตัวคั่น `|` ชนได้ถ้าข้อมูลมี `|` (ข้อจำกัด section 0)

---

## 6. Guard ก่อนโหลด (กันลบผิด)

| Guard | เงื่อนไข | ผล |
|---|---|---|
| idempotent | status.load_status = LOADED แล้ว | ข้าม (ไม่ทำซ้ำ) |
| source ว่าง | source company นี้ 0 แถว | หยุด → load_status=SKIPPED_EMPTY_SOURCE |
| key ซ้ำ | (company + key_cols) ซ้ำใน source | หยุด → load_status=FAILED (DUPLICATE_KEY) |
| ลบมากผิดปกติ | delete count **> 20% ของ active AND > 10 แถว** | หยุด → load_status=FAILED (DELETE_THRESHOLD) |

- เกณฑ์ลบใช้ **เงื่อนไขคู่** กันบริษัทเล็ก (3 ตำแหน่งลบ 1 = 33% แต่ไม่ถึง 10 แถว → ผ่าน)
- **โหลดครั้งแรก** (active=0): ข้าม guard ลบ (ตัวหารเป็นศูนย์ + ยังไม่มีอะไรให้ลบ)
- เกณฑ์ (20%, 10) เป็น config ปรับได้

---

## 7. Logic — เทียบกับ is_active=1 ทุก row_state

| กรณี | เงื่อนไข | การกระทำ |
|---|---|---|
| **INSERT** | ไม่มีแถว is_active=1 เลย | insert: is_active=1, ACTIVE, valid_from=cycle-01, valid_to=NULL |
| **UPDATE** | มี is_active=1 ACTIVE, hash ต่าง | ปิดเก่า (is_active=0, valid_to=cycle-01) + insert ใหม่ ACTIVE |
| **NOCHANGE** | มี is_active=1 ACTIVE, hash เท่า | ข้าม |
| **DELETE** | มี is_active=1 ACTIVE, หายจาก source | ปิดเก่า + insert แถว DELETED |
| **SKIP-DELETE** | มี is_active=1 DELETED, ยังไม่มีใน source | ข้าม (ไม่สร้าง DELETED ซ้ำ) |
| **RE-APPEAR** | มี is_active=1 DELETED, source กลับมามี | ปิด DELETED + insert ใหม่ ACTIVE |

**แถว DELETED เก็บค่าอะไร:**
- copy ค่าข้อมูล (employee_name/status/effective_date) **จากแถว ACTIVE ล่าสุด** (snapshot ตอนลบ)
- `row_hash` = **เท่าเดิมจากแถว ACTIVE** (ไม่คำนวณใหม่ — ไม่มีข้อมูล source ให้คำนวณ)
- `valid_from` = cycle-01 ของรอบที่ตรวจเจอการลบ, `deleted_at` = now, valid_to = NULL

> INSERT = "ไม่มี is_active=1 เลย" (ไม่ใช่ "ไม่มีใน source") → re-appear ไม่ชน unique index

---

## 8. idempotent — เช็คจาก status (ไม่ใช่ target)

- เช็ค **`status.load_status = LOADED`** เป็นหลัก (ไม่เช็คจาก target เพราะรอบ NOCHANGE ล้วนไม่มีแถวใหม่ → หา batch key ไม่เจอ → โหลดซ้ำ)
- target + status commit ใน **1 transaction ต่อ (request/company)** → status เชื่อถือได้
- ล้มกลางคัน → rollback ทั้งคู่ → รันซ้ำเริ่มใหม่สะอาด

---

## 9. Cancel

### POC — cancel ได้เฉพาะ "ก่อนโหลด" (แบบง่าย)
- **ยังไม่โหลด** (status.load_status ≠ LOADED): cancel ที่ status store ได้เลย (APPROVED → CANCELLED)
  — scan วันที่ 1 จะไม่หยิบ (นับเฉพาะ APPROVED) → ไม่มีอะไรเข้า target → ไม่ต้องย้อน
- **โหลดแล้ว** (load_status = LOADED): **ต้อง manual** (POC ไม่ทำ auto-compensation)
  เพราะการย้อน target แบบ append-only ที่ถูกต้องต้องคืนเวอร์ชันก่อน batch ซึ่งซับซ้อน (ดู prod plan)

> ⚠️ **ห้ามทำแบบ "ปิด batch + insert CANCELLED"** — ผิดหลัก append-only: key ที่ batch นี้แค่ UPDATE
> (ไม่ได้สร้างใหม่) จะกลายเป็น CANCELLED แล้วหายจาก "ใช้งานได้จริง" ทั้งที่ก่อนโหลดยังใช้อยู่

### Production plan — compensation เต็ม (ยังไม่ทำใน POC)
- เพิ่มคอลัมน์ `closed_by_batch_key` ใน target (รู้ว่าแต่ละแถวถูกปิดโดย batch ไหน)
- cancel = เขียน **แถวชดเชย** คัดลอกค่าเวอร์ชัน **ก่อน** batch นี้ กลับมาเป็น is_active=1 (append-only)
- ทำได้เฉพาะเมื่อ **ยังไม่มี batch หลังจากนั้นมาแตะ key เดียวกัน** (ไม่งั้นต้อง manual review)
- เชื่อมกับ `cancel_after_approval` ใน status store (APPROVED → CANCEL_REQUESTED → CANCELLED_REVERSED)

---

## 9.1 คอลัมน์ที่เพิ่มใน approval_status + ค่า load_status

เพิ่ม 3 คอลัมน์ใหม่ (migrate ไม่ลบของเก่า): `load_batch_key`, `loaded_at`, `load_status`

> **อัปเดต:** `approval_status.load_batch_key` ถูกถอดแล้ว (cancel ทำแบบ manual —
> `sql/migrate_drop_comment_apptype_batchkey.sql`). batch key ยังอยู่ใน target table
> (`non_sap_target` / `hr_position_target`); ตารางด้านล่างเป็นดีไซน์เดิม

**`applied_scd2_keys` (มรดก Databricks) ถูก deprecate/drop แล้ว** — `load_batch_key` ทำหน้าที่
ทั้ง idempotent และเป็นตัวเชื่อม status→target สำหรับ cancel (ดู `sql/migrate_drop_applied_scd2_keys.sql`):
| คอลัมน์ | เก็บอะไร | ใช้ตอน |
|---|---|---|
| `load_batch_key` | รหัส batch เดียว `cycle:request:company` (unified: `cycle:source:company`) | idempotent (กันโหลดซ้ำ) + cancel case B ย้อนแถว |
| `load_status` | LOADED / FAILED / SKIPPED_EMPTY_SOURCE / SUPERSEDED | แยก case cancel + กัน scan ซ้ำ |

| load_status | ความหมาย |
|---|---|
| `LOADED` | โหลดเข้า target สำเร็จ |
| `FAILED` | หยุดเพราะ guard (DUPLICATE_KEY / DELETE_THRESHOLD) — รอคนตรวจ |
| `SKIPPED_EMPTY_SOURCE` | source company ว่าง — ข้าม (ไม่ลบทั้งบริษัท) |
| `SUPERSEDED` | มี request ใหม่กว่าในรอบเดียวกัน (company เดียว) — ไม่โหลดอันนี้ |
| (ว่าง/NULL) | ยังไม่ถึงรอบโหลด (ยัง APPROVED เฉยๆ) |

---

## 10. ตัวอย่าง (P1001 company 1000)

| row_sk | position_id | employee_status | effective_date | valid_from | valid_to | is_active | row_state |
|---|---|---|---|---|---|---|---|
| 1 | P1001 | Active | 2024-01-15 | 2027-01-01 | 2027-02-01 | 0 | ACTIVE |
| 2 | P1001 | Resigned | 2027-01-31 | 2027-02-01 | 2027-03-01 | 0 | ACTIVE |
| 3 | P1001 | Resigned | 2027-01-31 | 2027-03-01 | NULL | 1 | DELETED |

(แถว 3 = DELETED: copy ข้อมูลจากแถว 2, hash เดิม, deleted_at=รอบ 2027-03)

---

## 11. ไฟล์ที่จะสร้าง

| ไฟล์ | หน้าที่ |
|---|---|
| `sql/target_hr_position.sql` | target + unique index + migrate status (add load_batch_key/loaded_at/load_status) + key_cols ใน config |
| `src/scan_load.py` | scan + guard ครบ + 6 กรณี + transaction + log + cancel helper |
| `tests/test_scan_load.py` | 6 กรณี + guard 4 ตัว + idempotent (NOCHANGE rerun) + per-company + first-load |

---

## 12. สรุปการตัดสินใจ (รอบ 4)

- key = config เป็น **รายการคอลัมน์** (POC default [position_id]); hash/index สร้างจาก config ✅
- COALESCE + TRIM ก่อน hash + date 112 + คำนวณฝั่ง SQL ✅
- idempotent เช็คจาก **status.load_status** + transaction ต่อ company ✅
- **1 request = 1 company** + **1 company ≤ 1 APPROVED/รอบ** (เกิน → เลือกล่าสุด, อื่น=SUPERSEDED) ✅
- load_batch_key = **cycle:request:company** ✅
- guard ลบ = **>20% AND >10 แถว** + ข้ามถ้า first-load ✅
- แถว DELETED copy ข้อมูลจาก active ล่าสุด + hash เดิม ✅
- cut-off = วันที่ 1 00:00 (+07) → เทียบเป็นเวลาไทย strict `<` ✅
- effective_date (ธุรกิจ) ≠ valid_from (รอบโหลด) เขียนแยก ✅
- scan รันทีละตัว (prod: sp_getapplock) ✅
- **cancel: POC ทำได้เฉพาะก่อนโหลด; โหลดแล้ว = manual** (ไม่ทำ "ปิด batch + CANCELLED" ที่ผิดหลัก) ✅
- source ว่าง / บริษัทปิดจริง = manual ✅
- snapshot = "ตอนส่งการ์ด" (POC อ่าน source สด = ข้อจำกัด) ✅

---

## 11. Monthly snapshot `NON_SAP_<yyyyMM>` (ขั้นหลัง merge)

ถ่ายภาพ target หลัง merge → ตารางแยกต่อเดือน (freeze) สำหรับตรวจย้อนหลัง
"ณ สิ้นเดือนนั้นข้อมูลเป็นอย่างไร" (ไฟล์: `src/snapshot.py`)

**สรุป design ที่ lock:**
- ชื่อ `dbo.NON_SAP_<yyyyMM>` (cycle 2026-10 → `NON_SAP_202610`) · schema ผ่าน `SNAPSHOT_SCHEMA`
- เก็บเฉพาะ `is_active=1` (= ภาพ ณ สิ้นรอบ; รวมแถว DELETED ที่ถูกมาร์คเดือนนี้ซึ่งก็ is_active=1)
- คอลัมน์ = copy จาก target + `source_system='NON_SAP'` (คงที่) + `snapshot_cycle` + `snapshot_taken_at`
- PK (company_code, position_id) — ตรงกับ `UQ_target_active` → ไม่ควรชนถ้า target ปกติ
- **guard ความครบ:** "ควรมา" = routing_rule active; ดูผล scan ล่าสุดต่อ company
  (กรอง `result NOT LIKE 'SNAPSHOT%'`, `<>SUPERSEDED`, `dry_run=0`):
  - LOADED → ครบ · SKIPPED_EMPTY_SOURCE → ดู baseline ล่าสุดก่อน cycle (LOADED→block / อื่น→ผ่าน+warn)
  - FAILED_*/NO_CONFIG/BAD_CONFIG → ขาด · ไม่มีผล scan → ใช้ APPROVED แยกกลุ่ม A/B
  - ขาด → BLOCKED (exit 2) เว้น `--force`
- **overwrite:** default skip; `--overwrite` เท่านั้น; `--force`/`--overwrite` อิสระต่อกัน
- **4 เฟส (กัน error 3964 + atomic):** 0 CREATE __tmp (keys NOT NULL) · 1 SNAPSHOT-isolation txn
  (guard recount + COUNT + INSERT SELECT) · 2 ADD PK บน __tmp · 3 READ-COMMITTED txn
  (DROP เดิม + sp_rename ตาราง + sp_rename constraint + log)
- **applock** `NON_SAP_SNAPSHOT_<yyyyMM>` ครอบทั้ง 4 เฟส (กันรันซ้อนตัวเอง)
- log → `scan_load_log` result: `SNAPSHOT`/`SNAPSHOT_SKIPPED`/`SNAPSHOT_BLOCKED`/`SNAPSHOT_FAILED`
- scheduler เรียก snapshot ต่อหลัง scan สำเร็จ **ไม่ส่ง `--force`/`--overwrite`** (คนตัดสิน)

**⚠️ PROD NOTES (ยังไม่ทำใน POC):**
1. **sp_getapplock ร่วมกับ scan_load:** ปัจจุบัน applock ของ snapshot กันเฉพาะ snapshot รันซ้อนกันเอง
   ควรใช้ lock ชื่อร่วมกับ scan_load เพื่อกัน scan รันซ้อน snapshot (การเทียบ count เป็น defense รอง)
2. **DELETED-on-empty-source:** ตอนนี้ source ว่าง = SKIPPED (ไม่แตะ target) → snapshot ของบริษัท
   ที่เพิ่งปิดจะยังค้างแถว active เก่า จนกว่าจะ manual. guard เคส C (LOADED→SKIPPED) จับจังหวะนี้ให้
   คนยืนยัน 1 ครั้งด้วย `--force`. ทางแก้จริง = ให้ scan มาร์ค DELETED ทั้งบริษัทเมื่อ source ว่าง
3. **single-table option:** ทางเลือกเก็บทุกเดือนในตารางเดียว `NON_SAP_SNAPSHOT` + `snapshot_cycle`
   เป็น key (query ข้ามเดือนง่ายกว่า) — POC ทำตาม convention `NON_SAP_yyyyMM` ที่กำหนดไว้
4. **source_system filter:** POC มี source เดียว (NON_SAP) → snapshot ทั้ง target. prod ที่มี SAP ด้วย
   ต้องเพิ่มคอลัมน์ source_system ลง target แล้วกรองตอน snapshot (โครง snapshot เผื่อคอลัมน์ไว้แล้ว)
