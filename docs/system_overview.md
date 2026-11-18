# ภาพรวมระบบ Team Approval — หลักการทำงาน + โครงสร้างตาราง

> ⚠️ **หัวข้อ 3.5, 3.6, 3.7 และ 3.10 (snapshot, ตารางปลายทาง, ODS) เขียนตามโครงเดิม 7 คอลัมน์ + `attributes_json`** ตอนนี้ตารางปลายทางและ
> snapshot ของ source ที่ใช้งานจริงเป็นแบบ WIDE (คอลัมน์เหมือน `hr`) ดู **`docs/wide_layout.md`** ส่วน flow (หัวข้อ 2),
> state machine ของ `approval_status`/`approval_log` และ `routing_rule` ยังเป็นตามนี้

เอกสารนี้อธิบาย 2 เรื่องหลัก:
1. **ระบบทำงานยังไง** — flow ตั้งแต่ส่งการ์ดอนุมัติ จนข้อมูลเข้า target
2. **แต่ละตารางเก็บอะไร + logic ที่เกี่ยวข้อง**

เขียนจากโค้ดและ schema จริง (ไม่ใช่สเปคเดิม) — อ้างอิงไฟล์ `src/*.py` และ `sql/*.sql`

---

## 1. ระบบนี้ทำอะไร

ระบบรับข้อมูล HR จากหลายแหล่ง (ODS) แล้วให้คนอนุมัติผ่านการ์ดใน Microsoft Teams
ก่อนจะ merge เข้าตารางปลายทางรวม `dbo.non_sap_target` แนวคิดหลักคือ:

- **อนุมัติก่อน แล้วค่อยเข้า target** — ไม่มีข้อมูลเข้าปลายทางโดยไม่ผ่านการอนุมัติ
- **ผู้อนุมัติเห็นชุดไหน ก็ merge ชุดนั้น** — ตอนส่งการ์ดจะ "ถ่ายภาพ" (snapshot) ข้อมูล ณ
  ตอนนั้นเก็บไว้ merge อ่านจาก snapshot ไม่ใช่ ODS สด ข้อมูล ODS ที่เปลี่ยนหลังส่งการ์ด
  จะไม่กระทบรอบที่อนุมัติไปแล้ว
- **ทุกอย่าง idempotent** — รันซ้ำได้ ไม่ทำข้อมูลซ้ำหรือเพี้ยน

### ช่องทางและองค์ประกอบ

| ส่วน | หน้าที่ |
|------|---------|
| Power Automate (PA) | ส่งการ์ดเข้า Teams + ยิง callback กลับมาเมื่อมีคนกด |
| FastAPI callback (`callback_app.py`) | รับผล approve/reject จาก PA |
| Azure SQL | เก็บ state, audit, config, snapshot, target ทั้งหมด |
| สคริปต์งานรายวัน/รายเดือน (`scheduler/`) | expire, escalate, scan, retention |

---

## 2. Flow การทำงาน (เรียงตามลำดับชีวิตของการ์ด 1 ใบ)

### Flow 1 — ส่งการ์ด (`send_card.py`)

1. อ่าน config ว่า (source, company) นี้ ใครเป็นผู้อนุมัติ ปลายทางคือ table ไหน
   (`config_store.resolve_card_context`)
2. **Clone snapshot** ภาพ ODS ปัจจุบันเข้า `approval_snapshot` ก่อน (`snapshot_source.clone_on_send`)
   — ยอดบนการ์ดและชุดที่จะ merge มาจาก snapshot ตัวเดียวกัน
3. ปั้น Adaptive Card (`card_builder.build_payload`)
4. ยิงไป Power Automate (ข้ามถ้า `DRY_RUN=1`)
5. **บันทึกสถานะ `PENDING`** ลง `approval_status` (`register_send`)

> ลำดับสำคัญ: ยิง PA **ก่อน** บันทึก PENDING ถ้า PA ปฏิเสธจะได้ไม่มี PENDING ค้าง
> แต่ถ้า PA สำเร็จแล้ว DB เขียนไม่ได้ จะ log `[CRITICAL]` เตือนให้ตามแก้มือ (การ์ดถึงคนแล้วแต่ไม่มี record)

### Flow 2 — รับผลอนุมัติ (`callback_app.py`)

PA ยิง POST มาที่ `/approval/callback` ลำดับการทำงาน:

1. **ตรวจ token** (Bearer) แบบ constant-time
2. **validate payload** (`ApprovalDecision.validate`)
3. **เทียบผู้กดกับ owner/admin** ใน config → ตั้ง `responder_role` (OWNER/ADMIN)
   ถ้าผู้กดไม่ตรงทั้งคู่ → `UNAUTHORIZED_RESPONDER`
4. **`claim()` audit ก่อน** — ด่านกันกดซ้ำ (idempotency) ถ้าเคยกดแล้ว → `DUPLICATE_IGNORED`
5. **`mark_decision()`** ประทับสถานะ APPROVED/REJECTED แบบ atomic (เช็คการ์ดใบล่าสุด + ยังไม่หมดอายุ)
   ถ้าการ์ดเก่า/หมดอายุ/ตัดสินไปแล้ว → `complete()` audit แล้วตอบ `REJECTED_STAMP`
6. **`complete()`** audit เมื่อสำเร็จ

> หลักการ: audit claim ต้องมาก่อน stamp เสมอ — ถ้า stamp ก่อนแล้ว audit พัง จะได้สถานะที่เปลี่ยนไปแล้ว
> แต่ไม่มีร่องรอยกันกดซ้ำ

### Flow 3 — scan + merge เข้า target (`scan_unified.py` + `unified_load.py`)

งานรายเดือน (วันที่ 1): หยิบการ์ดที่ APPROVED แล้ว merge เข้า `dbo.non_sap_target`

- เลือกการ์ดใบล่าสุดต่อ (source, company) ใบเก่าทำเป็น `SUPERSEDED`
- `unified_load.merge_one` อ่านจาก **snapshot** (ไม่ใช่ ODS สด) แล้วทำ SCD-style merge:
  insert ของใหม่ / close ของที่เปลี่ยน / mark DELETED ของที่หายไป
- จบแล้ว snapshot ตารางปลายทางเป็น `NON_SAP_<yyyyMM>` (read-only, ไว้ย้อนดู)

การ์ด merge มี **guard** หลายชั้นก่อนแตะ target (ดูหัวข้อ merge logic ด้านล่าง)

### Flow 4 — หมดอายุ + ส่งใหม่ (`expire_and_resend.py`)

งานรายวัน: การ์ด PENDING ที่เลยกำหนด →

1. `mark_expired()` เปลี่ยนเป็น EXPIRED แบบ atomic (เฉพาะถ้ายัง PENDING + card_version ตรง)
2. ตัดสินด้วยเส้นตัดรายเดือน (`_cycle_cutoff` = วันที่ 1 ของเดือนถัดจาก cycle):
   - **ยังไม่ถึง cutoff** → resend การ์ดใหม่ (`card_version + 1`) ผ่าน `send_card` เส้นทางเดียวกับส่งครั้งแรก
   - **ถึง/เลย cutoff (lapse)** → คง EXPIRED ค้างไว้ **ไม่ resend** (นับเป็น `lapsed` ใน summary) —
     การ์ดตกรอบโหลดแล้ว EXPIRED ค้าง = source ไม่ถูกตัดสินใจทั้งรอบ

> ใบเดียวที่ resend ล้ม (config/cycle ผิด) จะถูกบันทึกเป็น error แล้วไปใบถัดไป — ไม่ล้มทั้ง batch
> การ์ด lapse ยัง resubmit ด้วยมือได้ (EXPIRED อยู่ใน `_RESUBMITTABLE`) และโผล่ในส่วนไฮไลต์ของ `run/status.ps1`

### Flow 5 — escalate ให้ admin (`escalate_to_admin.py`)

งานรายวัน: การ์ด PENDING ที่ owner ยังไม่กดและใกล้หมดอายุ → ส่งการ์ดซ้ำให้ admin
(owner ยังกดใบเดิมได้ authz ยอมรับทั้งคู่) มาร์ค `escalated_at` กัน escalate ซ้ำ

### งานดูแล — retention (`retention_purge.py`)

ล้างแถวเก่าของตาราง log (append-only) ให้เหลือ ~1 ปี และลบ snapshot ของ request ที่จบ
lifecycle แล้ว ลบทีละ batch (transaction สั้นๆ) มี `_MIN_DAYS=30` กันเผลอล้างเกิน

---

## 3. โครงสร้างตาราง (แต่ละตารางเก็บอะไร + logic)

ระบบมี 3 schema: `approval` (state/config/snapshot), `ops` (freshness), `dbo` (ODS + target)

> **หมายเหตุ:** NULL? = ✓ คือ NULL ได้, ✗ คือ NOT NULL · key columns ที่เป็น CS_AS
> หมายถึง collation `Latin1_General_100_CS_AS` (case-sensitive + มี `CHECK` กัน trailing space)

### 3.1 `approval.approval_status` — ศูนย์กลาง state machine

เก็บสถานะปัจจุบันของการ์ดแต่ละใบ **1 แถว = 1 (cycle_id, request_id)**

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `cycle_id` | NVARCHAR(64) CS_AS | ✗ | รอบเดือน (PK) เช่น `2026-11` |
| `request_id` | NVARCHAR(128) CS_AS | ✗ | รหัสคำขอ (PK) ประกอบเองเป็น `<source_key>:<routing_value>` เช่น `HR_POSITION:1000` |
| `source_system` | NVARCHAR(16) | ✗ | `NON_SAP` / `SAP` |
| `status` | NVARCHAR(32) | ✗ | `PENDING` / `APPROVED` / `REJECTED` / `EXPIRED` |
| `card_version` | INT | ✗ | เวอร์ชันการ์ด (>=1) เพิ่มทุกครั้งที่ resend |
| `event_id` | NVARCHAR(128) | ✓ | id การส่งครั้งล่าสุด (ผูกกับ callback) |
| `notified_at` | DATETIME2(3) | ✓ | เวลาที่ส่งการ์ด |
| `expires_at` | DATETIME2(3) | ✓ | เวลาหมดอายุ |
| `responded_at` | DATETIME2(3) | ✓ | เวลาที่ผู้ใช้กดตอบ |
| `responded_by` | NVARCHAR(256) | ✓ | UPN/อีเมลผู้กดจริง (เขียนตอน callback เท่านั้น) |
| `record_count` | BIGINT | ✓ | จำนวนแถวในภาพ (>=0) |
| `target_table` | NVARCHAR(256) | ✓ | ตารางปลายทาง |
| `source_key` | NVARCHAR(128) CS_AS | ✓ | source ของการ์ดนี้ |
| `routing_value` | NVARCHAR(256) CS_AS | ✓ | รหัสบริษัท |
| `source_table` | NVARCHAR(256) | ✓ | ตาราง source |
| `resend_count` | INT | ✗ | จำนวนครั้งที่ส่งซ้ำ (default 0; escalate ก็นับ) |
| `updated_at` | DATETIME2(3) | ✗ | เวลาแก้ล่าสุด (default เวลาไทย ICT) |
| `loaded_at` | DATETIME2(3) | ✓ | เวลาที่โหลดเข้า target |
| `load_status` | NVARCHAR(32) | ✓ | `LOADED` / `FAILED` / `SKIPPED_EMPTY_SOURCE` / `SUPERSEDED` |
| `escalated_at` | DATETIME2(3) | ✓ | เวลา escalate ให้ admin (NULL = ยังไม่) |
| `responder_role` | NVARCHAR(16) | ✓ | `OWNER` / `ADMIN` — ใครกดจริง |
| `waiting` | NVARCHAR(256) | ✓ | การ์ด PENDING **รอใครกด** (UPN ที่ส่งการ์ดใบล่าสุดไปหา; NULL เมื่อจบแล้ว) |
| `action` | NVARCHAR(16) | ✓ | เหตุการณ์ล่าสุด: `SENT` / `RESEND` / `EXPIRED` / `RESPONDED` |

**state transition:**
```
PENDING ──approve──> APPROVED ──(scan/merge)──> load_status=LOADED
   │
   ├──reject──> REJECTED ──resubmit──> PENDING (v+1)
   └──expire──┬─ ก่อนวันที่ 1 เดือนถัดจาก cycle ─> EXPIRED ──resend──> PENDING (v+1)
              └─ ถึง/เลยวันที่ 1 (lapse) ────────> EXPIRED (ค้าง ไม่ resend)
```

**logic สำคัญ:**
- ทุก transition ที่แข่งกันได้ (callback ชน expire) ใช้ `UPDATE ... WHERE status/card_version ตรง`
  แล้วเช็ก `@@ROWCOUNT` → atomic ไม่ต้อง lock (ไม่ได้ใช้ ROWVERSION — คอลัมน์ row_ver ถูกลบแล้ว)
- `mark_decision` เขียนได้เฉพาะถ้ายัง PENDING + card_version ตรง + ยังไม่หมดอายุ
- resend/resubmit ล้าง `load_status`, `loaded_at`, `escalated_at` = NULL (escalate คง `escalated_at`)
- `waiting` เขียนตอนส่งการ์ด (owner / admin ถ้า escalate) และล้างเป็น NULL ตอน approve/reject/expire
- `action`: ส่งครั้งแรก = `SENT`, ส่งซ้ำทุกแบบ (รวม escalate) = `RESEND`, หมดอายุ = `EXPIRED`,
  approve/reject = `RESPONDED`
- **เส้นตัดรายเดือน (lapse):** expire รันรายวัน ปกติ EXPIRED แล้ว resend ใบใหม่ทันที (EXPIRED
  เป็นสถานะชั่วคราว). **แต่พอถึง/เลยวันที่ 1 ของเดือนถัดจาก cycle** (เช่น cycle `2026-11` →
  cutoff `2026-12-01`) การ์ดตกรอบโหลดแล้ว จึง **ค้างเป็น EXPIRED ไม่ resend** = สัญญาณว่า
  source ไม่ถูกตัดสินใจทั้งรอบ (ยัง resubmit ด้วยมือได้). `run/status.ps1` ไฮไลต์ EXPIRED ค้างด้านบน

### 3.2 `approval.approval_log` — idempotency + audit ของ callback

**1 แถว = 1 `event_id`** กัน callback ถูกประมวลผลซ้ำ + เก็บ audit trail

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `event_id` | NVARCHAR(128) CS_AS | ✗ | PK — id การส่งการ์ด 1 ครั้ง |
| `request_id` | NVARCHAR(128) CS_AS | ✗ | รหัสคำขอ (trace กลับหา status) |
| `cycle_id` | NVARCHAR(64) CS_AS | ✗ | รอบเดือน |
| `card_version` | INT | ✗ | เวอร์ชันการ์ด (>=1) |
| `decision` | NVARCHAR(16) | ✗ | `APPROVE` / `REJECT` |
| `responded_by` | NVARCHAR(256) | ✗ | UPN/อีเมลผู้กด |
| `responded_at` | DATETIME2(3) | ✗ | เวลาที่ผู้ใช้กด (จาก callback) |
| `received_at` | DATETIME2(3) | ✗ | เวลาที่ระบบรับ callback (default เวลาไทย ICT) |
| `source_key` | NVARCHAR(128) CS_AS | ✓ | source |
| `routing_value` | NVARCHAR(256) CS_AS | ✓ | รหัสบริษัท |
| `processing_status` | NVARCHAR(32) | ✗ | `PROCESSING` / `COMPLETED` / `FAILED` |
| `processed_at` | DATETIME2(3) | ✓ | เวลาที่ประมวลผลเสร็จ |
| `error_type` | NVARCHAR(200) | ✓ | ชื่อ exception class (ถ้า fail) |
| `retry_count` | INT | ✗ | จำนวน retry (default 0) |
| `responder_role` | NVARCHAR(16) | ✓ | `OWNER` / `ADMIN` — กดในฐานะอะไร |
| `acted_on_behalf_of` | NVARCHAR(256) | ✓ | ถ้า ADMIN กดแทน: UPN ของ owner |

**logic (`audit_store.claim`):**
- event ใหม่ → INSERT เป็น PROCESSING คืน True
- event เดิมที่ยัง FAILED → retry ได้ (bump retry_count)
- event เดิมที่ PROCESSING/COMPLETED → คืน False (กดซ้ำ)
- event_id เดิมแต่ข้อมูลต่างกัน → `ValueError` (ชนกัน ไม่ใช่ retry)

### 3.3 `approval.source_registry` — ทะเบียน source (1 แถว/source)

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `source_key` | NVARCHAR(128) CS_AS | ✗ | PK — รหัส source |
| `source_system` | NVARCHAR(16) | ✗ | `NON_SAP` / `SAP` |
| `source_table` | NVARCHAR(256) | ✗ | ตาราง source |
| `staging_table` | NVARCHAR(256) | ✓ | ตาราง staging (ถ้ามี) |
| `routing_col` | NVARCHAR(128) | ✗ | คอลัมน์ที่ใช้ route เช่น `company_code` |
| `id_col` | NVARCHAR(128) | ✗ | business key |
| `approval_type` | NVARCHAR(64) | ✓ | `FINANCE` / `HR` ฯลฯ |
| `active` | BIT | ✗ | เปิดใช้งานไหม (default 1) |
| `updated_at` | DATETIME2(3) | ✗ | เวลาแก้ล่าสุด (default เวลาไทย ICT) |
| `src_view` | NVARCHAR(256) | ✓ | ตาราง/view ODS ที่ merge อ่าน |
| `expected_refresh_days` | INT | ✗ | รอบ refresh ที่คาดหวัง (default 30) |
| `grace_days` | INT | ✗ | วันผ่อนผันก่อนนับ STALE (default 0) |
| `delete_threshold_pct` | DECIMAL(5,2) | ✓ | เกณฑ์ % กันลบเยอะผิดปกติตอน merge |

### 3.4 `approval.routing_rule` — กติกาต่อ (source, company)

**1 แถว = 1 (source_key, routing_value)** — FK `source_key` → source_registry

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `source_key` | NVARCHAR(128) CS_AS | ✗ | PK (FK) |
| `routing_value` | NVARCHAR(256) CS_AS | ✗ | PK — รหัสบริษัท |
| `approver_upn` | NVARCHAR(256) | ✗ | owner (ผู้อนุมัติหลัก) |
| `approver_object_id` | NVARCHAR(64) | ✓ | Entra object id (GUID) ของ owner |
| `admin_upn` | NVARCHAR(256) | ✓ | admin กดแทนได้เมื่อ escalate |
| `admin_object_id` | NVARCHAR(64) | ✓ | Entra object id ของ admin |
| `target_table` | NVARCHAR(256) | ✗ | ตารางปลายทาง |
| `active` | BIT | ✗ | เปิดใช้งานไหม (default 1) |
| `updated_at` | DATETIME2(3) | ✗ | เวลาแก้ล่าสุด (default เวลาไทย ICT) |
| `closed_from_cycle` | CHAR(7) | ✓ | ตั้งแต่รอบนี้ไปถือว่าปิดบริษัท (merge mark DELETED) |

### 3.5 `approval.approval_snapshot_header` — หัวภาพ ณ ตอนส่งการ์ด

**1 แถว = 1 (cycle, source, company, card_version)** · `UQ_snaph_scope` กัน clone ซ้ำ

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `snapshot_header_id` | BIGINT IDENTITY | ✗ | PK |
| `cycle_id` | CHAR(7) | ✗ | รอบเดือน `YYYY-MM` |
| `source_key` | NVARCHAR(128) CS_AS | ✗ | source |
| `company_code` | NVARCHAR(64) CS_AS | ✗ | = routing_value |
| `card_version` | INT | ✗ | เวอร์ชันการ์ด (>=1) |
| `request_id` | NVARCHAR(128) CS_AS | ✗ | รหัสคำขอ |
| `row_count` | INT | ✗ | จำนวนแถวในภาพ (0 = ว่างจริง ไม่ใช่ไม่มีภาพ) |
| `captured_at` | DATETIME2(3) | ✗ | เวลาถ่ายภาพ (anchor ของ retention, default เวลาไทย ICT) |

### 3.6 `approval.approval_snapshot` — แถวในภาพ (7 canonical)

FK `snapshot_header_id` → header · `UQ_snap_bk` กัน business_key ซ้ำในภาพเดียว

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `snapshot_id` | BIGINT IDENTITY | ✗ | PK |
| `snapshot_header_id` | BIGINT | ✗ | FK → header |
| `cycle_id` | CHAR(7) | ✗ | รอบเดือน (ซ้ำ header เพื่อ seek ไม่ต้อง join) |
| `source_key` | NVARCHAR(128) CS_AS | ✗ | source |
| `company_code` | NVARCHAR(64) CS_AS | ✗ | รหัสบริษัท |
| `card_version` | INT | ✗ | เวอร์ชันการ์ด |
| `business_key` | NVARCHAR(128) CS_AS | ✗ | รหัส record |
| `record_name` | NVARCHAR(256) | ✓ | ชื่อ/คำอธิบาย |
| `record_status` | NVARCHAR(64) | ✓ | สถานะค่าดิบ |
| `effective_date` | DATE | ✓ | วันที่มีผล |
| `attributes_json` | NVARCHAR(MAX) | ✓ | field พิเศษเป็น JSON (CHECK ISJSON) |
| `source_as_of` | DATETIME2(3) | ✓ | ข้อมูล source สด ณ เวลาไหน |

### 3.7 `dbo.non_sap_target` — ตารางปลายทางรวม (unified)

รวมทุก source · `UQ_non_sap_active`: 1 (source, company, business_key) active ได้แถวเดียว

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `row_sk` | BIGINT IDENTITY | ✗ | PK |
| `source_key` | NVARCHAR(128) CS_AS | ✗ | business key (FK → source_registry) |
| `company_code` | NVARCHAR(64) CS_AS | ✗ | business key |
| `business_key` | NVARCHAR(128) CS_AS | ✗ | business key |
| `record_name` | NVARCHAR(256) | ✓ | ชื่อ/คำอธิบาย |
| `record_status` | NVARCHAR(64) | ✓ | สถานะค่าดิบ (hash ที่ raw) |
| `effective_date` | DATE | ✓ | วันที่มีผล |
| `attributes_json` | NVARCHAR(MAX) | ✓ | field พิเศษ JSON (CHECK ISJSON) |
| `row_hash` | VARBINARY(32) | ✗ | SHA2_256 ของ canonical ใช้ตรวจว่าเปลี่ยนไหม |
| `valid_from` | DATETIME2(3) | ✗ | เริ่มมีผลเวอร์ชันนี้ |
| `valid_to` | DATETIME2(3) | ✓ | สิ้นสุด (NULL = ยัง active) |
| `is_active` | BIT | ✗ | เวอร์ชันปัจจุบันไหม |
| `row_state` | NVARCHAR(16) | ✗ | `ACTIVE` / `DELETED` |
| `source_system` | NVARCHAR(16) | ✗ | default `NON_SAP` |
| `cycle_id` | CHAR(7) | ✗ | รอบที่โหลด `YYYY-MM` |
| `request_id` | NVARCHAR(128) CS_AS | ✗ | รหัสคำขอ |
| `load_batch_key` | NVARCHAR(256) CS_AS | ✗ | คีย์ batch ที่โหลด |
| `loaded_at` | DATETIME2(3) | ✗ | เวลาที่โหลด |
| `source_as_of` | DATETIME2(3) | ✓ | ข้อมูล source สด ณ เวลาไหน |
| `deleted_at` | DATETIME2(3) | ✓ | เวลาที่ mark DELETED |

### 3.8 `ops.source_load_status` — สถานะโหลดล่าสุด (1 แถว/(source, company))

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `source_key` | NVARCHAR(128) CS_AS | ✗ | PK |
| `company_code` | NVARCHAR(64) CS_AS | ✗ | PK |
| `last_cycle_id` | CHAR(7) | ✓ | รอบที่โหลดล่าสุด |
| `last_result` | NVARCHAR(32) | ✓ | ผลล่าสุด เช่น `LOADED` / `CLOSED` / `FAILED_*` |
| `last_loaded_at` | DATETIME2(3) | ✓ | เวลาที่โหลดสำเร็จล่าสุด |
| `last_attempt_at` | DATETIME2(3) | ✓ | เวลาที่ลองล่าสุด (รวมที่ fail) |
| `source_as_of` | DATETIME2(3) | ✓ | ข้อมูล source สด ณ เวลาไหน |
| `active_rows` | INT | ✓ | จำนวน active ใน target |

**logic:** `_upsert_status` ไม่ถอย `last_cycle_id` (เขียน cycle ใหม่เฉพาะเมื่อ >= เดิม)
ใช้ผ่าน view `ops.v_source_freshness` → flag: NEVER_LOADED / CLOSED / FAILING / STALE / OK

### 3.9 `approval.scan_load_log` — log การ merge ทุกครั้ง (append-only)

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `log_id` | BIGINT IDENTITY | ✗ | PK |
| `run_id` | NVARCHAR(64) | ✗ | uuid ต่อ 1 รอบ scan |
| `cycle_id` | NVARCHAR(64) | ✗ | รอบเดือน |
| `request_id` | NVARCHAR(128) | ✗ | รหัสคำขอ |
| `company_code` | NVARCHAR(64) | ✓ | รหัสบริษัท |
| `result` | NVARCHAR(32) | ✗ | `LOADED` / `SKIPPED_EMPTY_SOURCE` / `NO_CONFIG` / `REJECTED_OLDER_CYCLE` / `FAILED_DQ` / `CLOSED` / `SNAPSHOT*` / `FAILED_*` |
| `source_count` | INT | ✓ | จำนวนแถวใน source |
| `active_before` | INT | ✓ | active ใน target ก่อนโหลด |
| `inserted_count` | INT | ✗ | จำนวน insert (default 0) |
| `updated_count` | INT | ✗ | จำนวน update (default 0) |
| `deleted_count` | INT | ✗ | จำนวน delete (default 0) |
| `nochange_count` | INT | ✗ | จำนวนไม่เปลี่ยน (default 0) |
| `dry_run` | BIT | ✗ | รันแบบ dry-run ไหม (default 0) |
| `error_message` | NVARCHAR(2000) | ✓ | ข้อความ error |
| `started_at` | DATETIME2(3) | ✗ | เวลาเริ่ม |
| `finished_at` | DATETIME2(3) | ✗ | เวลาจบ (default เวลาไทย ICT) |

### 3.10 `dbo.ods_hr_position` / `ods_source_b` / `ods_source_c` — ODS canonical

ตารางต้นทาง ทุก source โครงเหมือนกันเป๊ะ · PK (company_code, business_key)

| ฟิลด์ | ชนิด | NULL? | เก็บค่าอะไร |
|-------|------|:----:|------------|
| `company_code` | NVARCHAR(64) | ✗ | รหัสบริษัท (= routing) |
| `business_key` | NVARCHAR(128) | ✗ | รหัส record (unique ต่อบริษัท) |
| `record_name` | NVARCHAR(256) | ✓ | ชื่อ/คำอธิบายหลัก |
| `record_status` | NVARCHAR(64) | ✓ | สถานะค่าดิบ |
| `effective_date` | DATE | ✓ | วันที่มีผล |
| `attributes_json` | NVARCHAR(MAX) | ✓ | field พิเศษ JSON (CHECK ISJSON) |
| `source_as_of` | DATETIME2(3) | ✓ | ข้อมูล source สด ณ เวลาไหน |

> merge ชี้ `src_view` มาที่ตารางนี้ตรงๆ ไม่ต้องมี view แปลง (contract check เช็กว่ามี 7 คอลัมน์นี้ครบ)

---

## 4. Merge logic โดยละเอียด (`unified_load.merge_one`)

ลำดับ guard ก่อนแตะ target (เรียงตามที่โค้ดทำ):

1. **validate cycle** ต้องเป็น `YYYY-MM`
2. **อ่าน config** — ไม่มี → `NO_CONFIG`
3. **cycle guard** — ถือ applock แล้วอ่าน `last_cycle_id` ถ้า cycle เก่ากว่า last → `REJECTED_OLDER_CYCLE`
4. **ตรวจ snapshot header** — ไม่มีภาพ → `FAILED_NO_SNAPSHOT`; rows ไม่ตรง row_count → `FAILED_SNAPSHOT_INCOMPLETE`
5. **DQ** — NULL key / business_key ซ้ำ → `FAILED_DQ`; ภาพว่าง (0 แถว) → `SKIPPED_EMPTY_SOURCE`
6. **delete threshold guard** — ถ้าจะลบเกินเกณฑ์ → `FAILED_DELETE_THRESHOLD`
7. **MERGE** — ทุก op scope ด้วย (source_key + company):
   - `_close_changed` ปิดแถวที่ hash เปลี่ยนหรือเคย DELETED
   - `_insert_new` insert ACTIVE สำหรับ key ที่ไม่มี active เหลือ
   - `_delete_detect` key ที่หายจากภาพ → ปิดเก่า + insert แถว DELETED
8. **upsert status + write log** ใน transaction เดียวกับ merge

**closing run** (ปิดบริษัท) — ไม่อ่าน snapshot มาร์ค DELETED ทั้ง scope → `CLOSED`

---

## 5. หลักการที่ยึดทั้งระบบ

- **Collation CS_AS** บน key columns — `'AB01'` ≠ `'ab01'` + `CHECK` กัน trailing space
- **ทุก query parameterized** — ค่าที่เป็น identifier (table/schema) ถูก validate ด้วย regex ก่อนต่อ string
- **atomic transition** — ใช้ conditional UPDATE + เช็ก rowcount แทน lock
- **idempotent ทุก flow** — รันซ้ำได้ (UQ constraint + cycle guard + audit claim)
- **snapshot-on-send** — merge อ่านภาพ ณ ตอนส่งการ์ด ไม่ใช่ ODS สด
