# Design: Snapshot ตอนส่งการ์ด — ผู้อนุมัติเห็นชุดไหน merge ชุดนั้น

สถานะ: IMPLEMENTED (โซน A) — โค้ด + SQL เขียนแล้ว (ดู §10). ยังรอ verify บน DB จริง (V8/RCSI + เทสต์)
ต่อยอดจาก: design_scan_load.md, design_unified_target.md, scan_unified.py, unified_load.py
แก้ปัญหา: VP กังวลว่า ODS ถูกแก้ระหว่างรออนุมัติ → ผู้อนุมัติเห็นข้อมูลไม่ตรงที่ส่งไป

---

## 0. โจทย์ (ตรงจาก requirement)

```
10:00  ODS: ABC Company, credit_limit = 1,000,000   (v1)
10:05  ส่ง Approval  → ต้องการให้ผู้อนุมัติตรวจ v1
10:10  ลูกค้าแก้ ODS: credit_limit = 2,000,000       (v2)
10:15  ผู้อนุมัติเปิดการ์ด
```

ปัญหา: ถ้าทุกอย่างอ่าน ODS สด ผู้อนุมัติเห็น 2,000,000 ทั้งที่ส่งไป 1,000,000
→ อนุมัติ/ปฏิเสธผิดชุด และตอน merge วันที่ 1 ยังอ่าน ODS สดอีก = โหลดชุดที่ไม่มีใครอนุมัติ

**หลักการที่ต้อง lock:** *"ผู้อนุมัติเห็นชุดไหน ตอน Approve ต้อง merge ชุดนั้นเป๊ะ"*
ข้อมูลที่อนุมัติต้อง **immutable** ตั้งแต่นาทีกดส่งการ์ด จนถึงนาที merge เข้า target

---

## 1. สถานะปัจจุบัน (ทำไมยังมีปัญหา)

ทีมรู้อยู่แล้วว่าเป็นช่องโหว่ — เขียนไว้ใน design_scan_load.md:
> "ข้อตกลงคือโหลดข้อมูล ณ ตอนส่งการ์ด แต่ POC อ่าน source สด"

3 จุดที่อ่าน ODS สด (ทั้งหมดต้องเปลี่ยนไปอ่าน snapshot):

| จุด | ไฟล์ | อ่านจาก | ผล |
|---|---|---|---|
| การ์ดโชว์ตัวเลข breakdown | `send_card.py` → `config_store.count_by_status` | ODS สด | เห็นยอด ณ ตอนเปิด ไม่ใช่ตอนส่ง |
| ปุ่ม View records | `sharepoint_export.export_cycle` | ODS สด | เปิดดูเจอ v2 |
| merge วันที่ 1 | `unified_load.merge_one` → `src.v_<source_key>` | ODS สด (ผ่าน view) | โหลด v2 ที่ไม่มีใครอนุมัติ |

`snapshot.py` / `snapshot_unified.py` ที่มีอยู่ **ไม่ใช่** ตัวนี้ — มันถ่ายภาพ *target หลัง merge* (freeze สิ้นเดือน)
คนละเฟสกับ "clone ODS ตอนส่งการ์ด"

---

## 2. หลักการออกแบบ (lock)

### 2.1 Snapshot = ภาพเต็มของ (source, company) ณ เวลาส่งการ์ด — ไม่ใช่แค่แถวที่เปลี่ยน

**เหตุผล (สำคัญที่สุดของ design นี้):** merge engine ปัจจุบันทำ **delete detection** —
แถวที่อยู่ใน target แต่ "หายจาก source" จะถูกมาร์ค DELETED ถ้า snapshot เก็บแค่ subset
(เฉพาะแถวที่แก้) merge จะเข้าใจผิดว่าแถวที่ไม่ได้ snapshot = ถูกลบ แล้วมาร์ค DELETED ผิด

ตัวอย่างที่จะพังถ้าเก็บแค่ subset:
```
Snapshot (subset) = { P1001 }                    ← เก็บแค่ตัวที่แก้
Target (is_active) = { P1001, P1002, P1003 }
merge: P1002, P1003 "หายจาก snapshot" → มาร์ค DELETED  ✗ ผิด (ผู้อนุมัติไม่เคยสั่งลบ)
```

ดังนั้น **snapshot ต้องเก็บทุกแถวของ (source, company) นั้น ณ เวลาส่ง** = ภาพเดียวกับที่
การ์ดสรุป (การ์ด count ทั้ง company อยู่แล้ว) = สิ่งที่ผู้อนุมัติเห็นจริง
→ merge อ่าน snapshot ล้วน ใช้ logic insert/update/delete/re-appear เดิมได้ครบ ไม่ต้องแตะ ODS อีก

### 2.2 Snapshot เป็น canonical (generic ทุก source)

ระบบมี canonical contract 7 คอลัมน์ (design_unified_target §2.1) ที่ `source_registry.src_view` ชี้ไป
snapshot เก็บ **7 คอลัมน์ canonical เดียวกัน** → ตารางเดียวรองรับทุก source ไม่ต้องสร้างต่อ source
และ merge คำนวณ row_hash สูตรเดียวกับ unified ได้ทันที (canonical เหมือนกันเป๊ะ)

> ⚠️ **สถานะจริงของ src_view (ตรวจกับ `sql/ods_sources.sql`):** design unified เดิมพูดถึง view
> `src.v_<source_key>` แต่ **ถูกลบไปแล้ว** — `ods_sources.sql` drop schema `src` ทิ้ง และ repoint
> `src_view` ให้ชี้ **ตาราง ODS canonical ตรง ๆ** (`dbo.ods_hr_position`) เพราะ ODS ทุกตัวเป็น
> canonical อยู่แล้ว clone จึง SELECT จากตาราง ODS (ค่าที่ `src_view` ชี้) ไม่ใช่ view
> → **ผลตามมา (ข้อ §2.2.1):** ไม่มี view ทำ TRIM/CAST ให้แล้ว clone ต้อง normalize เอง

### 2.2.1 clone ต้อง normalize เอง (เพราะไม่มี view แล้ว)

contract เดิม (design_unified_target §2.1) ให้ view รับผิดชอบ TRIM `record_name`/`record_status`
และ CAST ชนิดให้ตรง เพราะ merge ไม่ TRIM ในสูตร hash. เมื่อ view หายไป ODS canonical เก็บค่าดิบ
(เช่น backfill ใน ods_sources.sql TRIM ให้แค่ตอน MERGE จาก hr_position เดิม — ไม่การันตีทุก source)

→ **clone SELECT ต้องทำ normalize ชุดเดียวกับที่ view เคยทำ** ก่อน INSERT เข้า snapshot:
- `LTRIM(RTRIM(record_name))`, `LTRIM(RTRIM(record_status))`
- CAST ชนิดให้ตรง canonical (กัน truncate/ชนิดเพี้ยน)
- ถ้าไม่ทำ: row_hash ของ snapshot จะต่างจากที่ merge คำนวณในอดีต → UPDATE ปลอมรอบแรก
  (hash เปลี่ยนเพราะช่องว่างท้ายคำ) — นี่คือจุดที่ "drift ระหว่างภาพกับ hash" กลับมาถ้าลืม normalize

> ข้อดี: normalize ที่ clone **ที่เดียว** = ภาพที่ผู้อนุมัติเห็น = ค่าที่ merge จะ hash (ไม่มี drift)
> เป็น contract ใหม่: "snapshot ถือค่า canonical normalized" แทน contract เดิมที่ผูกกับ view

### 2.3 Immutable ต่อ (cycle, source, company, card_version)

1 ภาพ = 1 (cycle_id, source_key, company_code, card_version) เขียนครั้งเดียวตอนส่ง ห้ามแก้
resend (card_version +1) = เขียน **ภาพใหม่** ของ version ใหม่ (เก็บภาพเก่าไว้เพื่อ audit ว่าแต่ละใบส่งอะไร)
merge หยิบ **ภาพของ card_version ที่ถูก Approve** เท่านั้น

### 2.4 Snapshot คือ source-of-truth ของการ merge — ODS ไม่เกี่ยวหลังกดส่ง

หลังกดส่ง ไม่ว่า ODS จะเปลี่ยนยังไง (รวมถึงลูกค้าแก้ credit_limit, เพิ่ม/ลบแถว) merge ยึด snapshot
ตรงเจตนา VP 100%: approve ชุดไหน โหลดชุดนั้น

---

## 3. Schema — 2 ตาราง: header + rows (generic canonical)

**ทำไมต้องมี header แยก:** "ภาพว่าง" (ODS ว่างตอนส่ง, 0 แถว) กับ "ไม่มีภาพ" (การ์ดเก่าก่อน feature)
ในตารางแถวล้วนหน้าตาเหมือนกันเป๊ะ = 0 แถว → merge แยกไม่ออกว่าควรได้ `SKIPPED_EMPTY_SOURCE`
(ข้อ 1 §7) หรือ `FAILED_NO_SNAPSHOT` (ข้อ 5 §7). header 1 แถวต่อ scope เป็นตัวบอก "ภาพนี้ถูกถ่ายจริง"
และยังใช้ประโยชน์อีก 3 อย่าง: (1) `row_count` ให้ merge ตรวจว่าภาพครบ (นับ rows จริง = header.row_count),
(2) เป็น anchor retention ที่เดียว (ไม่ต้อง MIN/MAX ตารางแถว), (3) UQ ที่ header กัน clone ซ้ำได้สะอาด
กว่าเช็ก EXISTS บนตารางแถว.

### 3.1 `approval.approval_snapshot_header` — 1 แถวต่อ (cycle, source, company, card_version)

```sql
CREATE TABLE approval.approval_snapshot_header (
    snapshot_header_id BIGINT IDENTITY(1,1) NOT NULL,
    cycle_id        CHAR(7)        NOT NULL,     -- 'YYYY-MM'
    source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS NOT NULL,  -- = routing_value
    card_version    INT            NOT NULL,
    request_id      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    row_count       INT            NOT NULL,     -- จำนวนแถวในภาพ (0 = ว่างจริง, ไม่ใช่ไม่มีภาพ)
    captured_at DATETIME2(3)   NOT NULL CONSTRAINT DF_snaph_captured DEFAULT (DATEADD(HOUR, 7, SYSUTCDATETIME())),
    CONSTRAINT PK_approval_snapshot_header PRIMARY KEY (snapshot_header_id),
    CONSTRAINT UQ_snaph_scope UNIQUE (cycle_id, source_key, company_code, card_version),
    CONSTRAINT CK_snaph_cycle CHECK (
        cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
        AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12'),
    CONSTRAINT CK_snaph_row_count CHECK (row_count >= 0)
);
```

- `UQ_snaph_scope` = ตัวกัน clone ซ้ำ scope เดียวกัน (ส่งรัว/retry) — clone ครั้งที่สองชน UQ → no-op
- `row_count` เขียนพร้อมกับ rows ใน **transaction เดียว** = `COUNT(*)` ของ rows ที่ INSERT จริง
  (merge sanity-check: นับ rows จริง ต้องเท่า header.row_count ไม่งั้น = ภาพเพี้ยน/ค้างกลางทาง)

### 3.2 `approval.approval_snapshot` — rows (7 canonical)

```sql
CREATE TABLE approval.approval_snapshot (
    snapshot_id     BIGINT IDENTITY(1,1) NOT NULL,
    snapshot_header_id BIGINT      NOT NULL,     -- FK -> header (ผูกภาพ)
    -- key ของ scope (ซ้ำกับ header เพื่อให้ merge query ตรงโดยไม่ต้อง join ทุกครั้ง)
    cycle_id        CHAR(7)        NOT NULL,
    source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS NOT NULL,
    card_version    INT            NOT NULL,
    -- 7 canonical (ตรง contract design_unified_target §2.1)
    business_key    NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    record_name     NVARCHAR(256)  NULL,
    record_status   NVARCHAR(64)   NULL,
    effective_date  DATE           NULL,
    attributes_json NVARCHAR(MAX)  NULL,
    source_as_of DATETIME2(3)  NULL,
    CONSTRAINT PK_approval_snapshot PRIMARY KEY (snapshot_id),
    CONSTRAINT FK_snap_header FOREIGN KEY (snapshot_header_id)
        REFERENCES approval.approval_snapshot_header (snapshot_header_id),
    CONSTRAINT CK_snap_attr_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1)
);

-- 1 business_key มีได้แถวเดียวต่อ scope — กันแถวคู่ในภาพ (DQ ซ้ำ key)
CREATE UNIQUE INDEX UQ_snap_bk
    ON approval.approval_snapshot (snapshot_header_id, business_key);

-- merge หยิบทั้ง scope -> seek ด้วย key นำ (query แยกตาม cycle/source/company/card_version)
CREATE INDEX IX_snap_pick
    ON approval.approval_snapshot (source_key, company_code, cycle_id, card_version)
    INCLUDE (business_key);
```

**ทำไม FK ไป header + ซ้ำ key ลงตาราง rows:** FK ผูกภาพให้ลบ/ตรวจเป็นก้อนได้ ส่วน key ที่ซ้ำลง rows
ทำให้ merge query ด้วย `(source_key, company_code, cycle_id, card_version)` ได้ seek ตรง ไม่ต้อง join
header ทุกครั้ง (header ใช้ตอนตัดสิน SKIPPED vs NO_SNAPSHOT + sanity count เท่านั้น)

**Collation:** key columns (source_key, company_code, business_key) เป็น `Latin1_General_100_CS_AS`
ให้ตรงกับ `non_sap_target` / `source_registry` (merge join snapshot กับ target ต้องไม่ชน collation)

**ทำไม canonical ไม่ใช่ raw ODS:** ภาพต้องตรงกับที่ merge จะ hash (record_status raw, TRIM ที่ view)
ถ้าเก็บ raw ODS แล้ว merge คำนวณต่างสูตร จะเกิด UPDATE ปลอมรอบแรก — เก็บ canonical จบปัญหา

---

## 4. Flow (เทียบกับไดอะแกรม requirement)

```
ส่ง Approval (send_card)
  1. resolve config (source_registry.src_view, routing_rule)
  2. [CLONE] clone ภาพจากตารางที่ src_view ชี้ (dbo.ods_*) WHERE company_code = ?  (ภาพ ณ เวลานี้)
             + normalize (TRIM/CAST §2.2.1) ใน SELECT
             -> header (row_count) + rows (7 canonical) ใน transaction เดียว + SNAPSHOT isolation
  3. การ์ด count/summary อ่านจาก snapshot ที่เพิ่งเขียน (ไม่ใช่ ODS)
  4. (option) View records export จาก snapshot
  5. ยิง PA (Power Automate)          ← ยิงหลัง snapshot พร้อม + การ์ดถือยอดจาก snapshot
  6. register_send → PENDING          ← หลัง PA สำเร็จ (คงหลักการเดิม: ไม่มี status ค้างถ้า PA ล้ม)

ผู้อนุมัติเปิดการ์ด  → เห็นภาพจาก snapshot (ไม่ว่า ODS จะเปลี่ยนไปแล้ว)

Approve → scan_unified วันที่ 1
  7. merge_one อ่านจาก snapshot ของ (cycle, source, company, card_version ที่อนุมัติ)
     แทนตารางที่ src_view ชี้  → logic insert/update/delete/re-appear เดิมครบ
  8. target + log + source_load_status commit พร้อมกัน (เหมือนเดิม)

Reject → ไม่แตะ target (snapshot ค้างไว้เป็นหลักฐาน ลบตาม retention)
```

**ลำดับสำคัญ (clone ก่อน PA):** การ์ดต้องโชว์ยอดตั้งแต่ตอนยิง PA ถ้า clone หลัง PA การ์ดจะคำนวณ
ยอดจาก ODS สด = ช่องโหว่เดิมที่ design นี้ปิด จึงต้อง clone → count จาก snapshot → ยิง PA → register.
ถ้า PA ล้มหลัง clone: ภาพที่ค้างอยู่ **ไม่มีผลเสีย** เพราะไม่มี status อ้างถึง (merge หยิบเฉพาะภาพของ
request ที่ APPROVED) และ retry ส่ง version เดิม → UQ_snaph_scope ทำให้ clone เป็น no-op นำภาพเดิม
กลับมาใช้ได้ (idempotent).

---

## 5. จุดที่ต้องเปลี่ยน (เทียบไฟล์จริง)

### 5.1 `send_card.py` — clone ตอนส่ง (จุดใหม่หลัก)

ลำดับ: **clone → count จาก snapshot → ยิง PA → register_send** (เหตุผลลำดับ: §4)
- clone = **INSERT header + INSERT...SELECT rows ใน transaction เดียว** ภายใต้ SNAPSHOT isolation
  (ดู §9 — ไม่ optional): header.row_count = `COUNT(*)` ของ rows ที่ insert จริงในภาพนั้น
- ถ้า resend (card_version N): เขียนภาพ version N (ภาพเก่า N-1 คงอยู่)
- card count/summary ให้ query จาก snapshot ที่เพิ่งเขียน (ภาพเดียวกับที่ผู้อนุมัติจะเห็น) ไม่ใช่ ODS

**กันถ่ายซ้ำ (idempotent):** `UQ_snaph_scope` บน header กัน scope ซ้ำ — clone รอบสองชน UQ จับเป็น
no-op (นำภาพเดิมมาใช้ต่อ) ไม่ต้องพึ่ง EXISTS แยก (กัน race ส่งรัว 2 เธรดพร้อมกันได้จริงที่ชั้น DB)

### 5.2 `unified_load.merge_one` — อ่าน snapshot แทน view

เพิ่มพารามิเตอร์ว่า "อ่านจากไหน": default = snapshot ของ (cycle, source, company, card_version)
- **เปลี่ยนน้อยที่สุด:** ทำ **inline view / CTE** ชื่อเดียวกับ canonical columns แล้วใช้แทน `src_view`
  ในทุก step helper (`_close_changed`, `_insert_new`, `_delete_detect`, `_delete_count`, DQ)
  เพราะทุก helper SELECT เฉพาะ 7 canonical อยู่แล้ว → ชี้แหล่งไปที่ snapshot ได้ตรง ๆ
- **ตัดสิน "มีภาพไหม" จาก header (ก่อนแตะ rows):**
  - ไม่มีแถว header ของ (cycle, source, company, card_version) → `FAILED_NO_SNAPSHOT` (ข้อ 5 §7)
  - มี header, `row_count = 0` → `SKIPPED_EMPTY_SOURCE` (ข้อ 1 §7)
  - มี header, `row_count > 0` → merge ปกติ + **sanity check**: นับ rows จริงต้อง = header.row_count
    (ไม่เท่า → `FAILED_SNAPSHOT_INCOMPLETE` กันภาพค้างกลางทาง/เพี้ยน)
- contract check (`_check_contract`) ของ snapshot: snapshot เป็นตารางที่เราคุม schema เอง →
  ข้าม describe check ได้ (ภาพถูก validate ตั้งแต่ตอน clone ด้วย contract ของ view) — DQ ซ้ำ key
  ไม่ต้องเช็กซ้ำเพราะ `UQ_snap_bk` กันที่ชั้น clone แล้ว
- `card_version` ที่อนุมัติ: ดึงจาก `approval_status.card_version` ของ request นั้น (แถวที่ APPROVED)
  เพื่อหยิบภาพให้ตรงใบที่อนุมัติ (ไม่ใช่ version ล่าสุดเสมอไป ถ้ามี resend ซ้อน)

### 5.3 `scan_unified._list_loadable` — ส่ง card_version ต่อ

ปัจจุบัน select cycle_id/request_id/source_key/routing_value/responded_at/load_status แล้ว
→ เพิ่ม `card_version` ใน SELECT แล้วส่งให้ `merge_one` รู้ว่าจะหยิบภาพ version ไหน

### 5.4 `sharepoint_export.export_cycle` — export จาก snapshot

เปลี่ยน `_read_source_rows` ให้อ่านจาก `approval_snapshot` (filter cycle/source/company/card_version)
แทนอ่าน ODS ตรง — ปุ่ม View records จะโชว์ชุดเดียวกับที่อนุมัติ

### 5.5 เส้นเก่า `scan_load.py` (hr_position_target)

design_unified_target วาง unified เป็นเส้นหลัก generic และ scan_load เดิมเป็นเส้นคู่ขนานที่จะ deprecate
→ **snapshot ทำบนเส้น unified เท่านั้น** (ตรงกับที่ขอ "generic") เส้นเก่าไม่แตะ (คง "ไม่รื้อของเดิม")

---

## 6. ความถูกต้องของ merge เมื่ออ่าน snapshot (ไล่ทีละเคส)

ยืนยันว่า logic เดิมยังถูกเมื่อเปลี่ยนแหล่งจาก view เป็น snapshot (เพราะ snapshot = ภาพเต็ม):

| เคส | เงื่อนไข (เทียบ target is_active=1) | ผล | ถูกไหมเมื่ออ่าน snapshot |
|---|---|---|---|
| INSERT | key ใน snapshot, ไม่มี active ใน target | insert ACTIVE | ✓ ผู้อนุมัติเห็นแถวนี้ |
| UPDATE | key ใน snapshot, hash ต่าง | ปิดเก่า + insert ใหม่ | ✓ โหลดค่าที่อนุมัติ (1,000,000) |
| NOCHANGE | key ใน snapshot, hash เท่า | ข้าม | ✓ |
| DELETE | active ACTIVE ใน target, **ไม่มีใน snapshot** | มาร์ค DELETED | ✓ **เพราะ snapshot เป็นภาพเต็ม** (§2.1) |
| SKIP-DELETE | active DELETED, ไม่มีใน snapshot | ข้าม | ✓ |
| RE-APPEAR | active DELETED, กลับมาใน snapshot | ปิด DELETED + insert ACTIVE | ✓ |

**กับดักที่ design นี้กันไว้:** DELETE เคสจะถูกก็ต่อเมื่อ snapshot เป็นภาพเต็มเท่านั้น (§2.1) —
ถ้าใครเผลอเก็บแค่ subset เคสนี้พังทันที จึง lock ไว้เป็นหลักการข้อแรก

---

## 7. Edge cases ที่ต้องจัดการ

1. **ODS ว่างตอนส่ง (0 แถว):** clone เขียน **header (row_count=0) + 0 rows** → merge เห็น header มี
   แต่ row_count=0 → `SKIPPED_EMPTY_SOURCE` (ไม่มาร์ค DELETED ทั้งบริษัท) ตรงกับ guard "source ว่าง" เดิม
   → **แยกจากข้อ 5 ได้เพราะมี header**: 0 rows + มี header = ว่างจริง ≠ 0 rows + ไม่มี header = ไม่มีภาพ

2. **resend ก่อน approve (card_version 1→2):** ภาพ v2 ถ่ายใหม่จาก ODS ณ เวลา resend;
   v1 ยังอยู่ (audit) merge หยิบ v2 เพราะ status.card_version = 2 ตอน APPROVED

3. **approve แล้ว resubmit (REJECTED→ส่งใหม่):** `resubmit` (approval_store) advance card_version +1
   → ต้อง clone ภาพใหม่ตอน resubmit ด้วย (hook จุด resend ใน send_card ครอบคลุม)

4. **โหลดซ้ำ (idempotent):** merge idempotent ที่ `status.load_status='LOADED'` เหมือนเดิม —
   snapshot ไม่เปลี่ยน rerun ก็ได้ผลเดิม

5. **snapshot หาย/ไม่เคยถูกเขียน (ส่งการ์ดก่อนมี feature นี้):** **ไม่มีแถว header** ของ scope นั้น →
   `FAILED_NO_SNAPSHOT` (ไม่ fallback ไปอ่าน ODS สด — จะทำลายหลักการ) ให้คนส่งใหม่
   → header เป็นตัวแยกเคสนี้จากข้อ 1 (ว่างจริง) ได้เด็ดขาด — ตารางแถวล้วนแยกไม่ได้

6. **cutover ของเก่าที่ PENDING อยู่:** การ์ดที่ส่งก่อน deploy ยังไม่มี snapshot →
   ข้อ 5 จับเป็น FAILED_NO_SNAPSHOT ชัดเจน ไม่เงียบ (ปลอดภัยกว่าการเดา)

---

## 8. Lifecycle / Retention ของ snapshot

- snapshot เป็น **append-only** ต่อการ์ดทุกใบทุก version → โตเรื่อย ๆ เหมือน log
- ผูกเข้า `retention_purge` (design_retention): เพิ่ม snapshot เป็นตารางที่ 3 ที่ purge ได้
  anchor = `header.captured_at` (จุดเดียว ไม่ต้อง MIN/MAX ตารางแถว), strict `<` cutoff
- ลบ **เป็นก้อนต่อ header**: หา header ที่เข้าเกณฑ์ → ลบ rows (FK) → ลบ header (batched)
- **guard by-lifecycle (จุดต่างจาก log 2 ตัวเดิมที่ลบตามเวลาล้วน):** ลบได้เฉพาะภาพที่ request
  **จบ lifecycle แล้ว** — join `approval_status` ของ (cycle, request): ลบเมื่อ
  `status IN (REJECTED, EXPIRED)` **หรือ** (`status=APPROVED AND load_status=LOADED`)
  และ `captured_at < cutoff`. ห้ามลบภาพของ PENDING หรือ APPROVED-ยังไม่ LOADED (merge ยังต้องใช้)
- **แยกเป็น policy ของ snapshot โดยเฉพาะ** (ไม่ใช้ whitelist-by-time เฉย ๆ แบบ scan_load_log/approval_log)

---

## 9. Concurrency

### 9.1 clone ต้องเป็น atomic point-in-time read (ไม่ใช่ optional)

ภายใต้ READ COMMITTED แบบ locking (default ของ Azure SQL ถ้าไม่เปิด RCSI) การสแกน view ที่มี
คนแก้ ODS พร้อมกัน เสี่ยง 2 อย่าง:
- **อ่านแถวซ้ำ** (row เลื่อนตำแหน่งระหว่าง scan) → INSERT ชน `UQ_snap_bk` → clone ล้มทั้งภาพ
- **ข้ามแถว** → แถวนั้นหายจากภาพ → ตอน merge จะมาร์ค DELETED ผิด (ทั้งที่ผู้อนุมัติเห็น)

ทั้งคู่ทำลายหลักการ design นี้ จึง **บังคับ** (ไม่ optional):
- clone เป็น **`INSERT ... SELECT` statement เดียว** (ไม่ fetch มา Python แล้ว insert ทีละแถว)
- รันภายใต้ **SNAPSHOT isolation** (`SET TRANSACTION ISOLATION LEVEL SNAPSHOT`) หรือยืนยันว่า DB เปิด
  **RCSI** (`READ_COMMITTED_SNAPSHOT ON`) อยู่แล้ว — สำคัญเป็นพิเศษเมื่อ view join หลายตาราง
- header.row_count = `COUNT(*)` ของภาพนั้น นับใน snapshot txn เดียวกับ INSERT rows (เห็นจุดเวลาเดียว)
- ถ้า DB ปิด ALLOW_SNAPSHOT_ISOLATION ทั้ง 2 แบบ: clone ต้อง **fail ชัด** (ไม่ถอยไป READ COMMITTED
  เงียบ ๆ ซึ่งเปิดช่องซ้ำ/ข้ามแถว) — เป็น prerequisite ที่ต้องเปิดก่อน deploy feature นี้

### 9.2 ที่เหลือ

- **clone พร้อมกัน 2 ครั้ง (ส่งรัว):** `UQ_snaph_scope` ที่ header กัน scope คู่ที่ชั้น DB — ตัวที่สอง
  ชน UQ → จับเป็น no-op นำภาพเดิมมาใช้ (ไม่พึ่ง EXISTS ใน Python ที่มี TOCTOU race)
- **merge อ่าน snapshot:** snapshot immutable ระหว่าง merge → ไม่ต้อง lock ภาพ
  applock `(source_key, company_code)` เดิมของ merge ยังกัน worker ชนกันเหมือนเดิม

---

## 10. ไฟล์ที่สร้าง / แก้

| ไฟล์ | หน้าที่ |
|---|---|
| `sql/approval_snapshot.sql` | สร้าง `approval.approval_snapshot_header` + `approval.approval_snapshot` + FK + index (idempotent); ตรวจ/บังคับ RCSI หรือ ALLOW_SNAPSHOT_ISOLATION |
| `src/snapshot_source.py` (ใหม่) | `clone_on_send(...)` — INSERT header + INSERT...SELECT rows ใน SNAPSHOT txn เดียว (idempotent ผ่าน UQ_snaph_scope) + helper อ่านภาพ/ตัดสิน header |
| `src/send_card.py` (แก้) | ลำดับ clone → count จาก snapshot → ยิง PA → register_send |
| `src/unified_load.py` (แก้) | `merge_one` อ่าน snapshot ของ card_version ที่อนุมัติ แทนตารางที่ src_view ชี้; ตัดสิน header: FAILED_NO_SNAPSHOT / SKIPPED_EMPTY_SOURCE / sanity row_count |
| `src/snapshot_unified.py` (แก้) | guard: ค่า result ใหม่ (FAILED_NO_SNAPSHOT / FAILED_SNAPSHOT_INCOMPLETE) ตกกลุ่ม B = block ถูกต้อง — ไม่ต้องแก้ logic แต่ **ยืนยัน** ว่า block ถูก (อย่าให้หลุดเป็น "ครบ") |
| `src/scan_unified.py` (แก้) | `_list_loadable` ส่ง `card_version` ต่อให้ merge_one |
| `src/sharepoint_export.py` (แก้) | export จาก snapshot แทน ODS |
| `src/retention_purge.py` (แก้) | เพิ่ม purge snapshot (header-anchored, policy by-lifecycle ไม่ใช่ by-time ล้วน) |
| `sql/migrate_*.sql` | **ไม่ต้องแก้ CHECK** — `FAILED_NO_SNAPSHOT`/`FAILED_SNAPSHOT_INCOMPLETE` เข้า pattern `FAILED[_]%` ที่ CHECK เดิมอนุญาต (ตรวจแล้ว V3). ตั้งชื่อค่าใหม่ให้ขึ้นต้น `FAILED` เสมอ |
| `tests/test_approval_snapshot.py` (ใหม่) | เทสต์ §11 |

---

## 11. เทสต์ที่ต้องมี

- clone ตอนส่ง → ภาพมีครบทุกแถวของ (source, company) ณ เวลานั้น (ภาพเต็ม ไม่ใช่ subset)
- **core requirement:** ส่งการ์ด (v1=1,000,000) → แก้ ODS (2,000,000) → merge → target ได้ **1,000,000**
- ODS เพิ่มแถวใหม่หลังส่ง → merge ไม่ insert แถวนั้น (ไม่อยู่ใน snapshot)
- ODS ลบแถวหลังส่ง → merge **ไม่** มาร์ค DELETED แถวนั้น (ยังอยู่ใน snapshot = ผู้อนุมัติเห็น)
- delete detection ยังถูก: แถวที่ไม่อยู่ใน snapshot (ภาพเต็ม) ตั้งแต่ตอนส่ง → DELETED
- re-appear: snapshot มี key ที่ target เป็น DELETED → กลับมา ACTIVE
- resend v1→v2: 2 ภาพแยก; merge หยิบ v2 (version ที่ APPROVED)
- **ว่างจริง vs ไม่มีภาพ (แยกด้วย header):** ODS ว่างตอนส่ง → header row_count=0 → SKIPPED_EMPTY_SOURCE;
  ไม่มี header เลย → FAILED_NO_SNAPSHOT (เทสต์ 2 เคสนี้ให้ได้ผลต่างกันทั้งที่ rows = 0 เท่ากัน)
- row_count mismatch: ลบ rows ของภาพทิ้งบางส่วนให้ไม่ตรง header → merge ได้ FAILED_SNAPSHOT_INCOMPLETE
- idempotent: clone ซ้ำ version เดิม = header/rows ไม่เพิ่ม (ชน UQ_snaph_scope); merge rerun = ผลเดิม
- row_hash ของ snapshot = row_hash ที่ merge คำนวณ (ไม่มี UPDATE ปลอมรอบแรก)
- **concurrency clone:** แก้ ODS ระหว่าง clone (จำลอง) → ภาพยังครบ ไม่ซ้ำ/ไม่ข้ามแถว (ยืนยัน SNAPSHOT isolation)
- retention: ภาพของ request ที่ยัง PENDING/APPROVED-unloaded ไม่ถูกลบ; ภาพของ request จบแล้ว + เก่าเกิน cutoff ถูกลบ (ลบ rows ก่อน header ตาม FK)
- generic: source ที่สอง(SOURCE_B) clone+merge ผ่าน snapshot เดียวกันได้ (ไม่ hardcode HR)

---

## 12. สรุปการตัดสินใจ

- snapshot = **ภาพเต็มของ (source, company) ณ เวลาส่ง** (ไม่ใช่ subset) — จำเป็นต่อ delete detection ✅
- **2 ตาราง header + rows:** header แยก "ว่างจริง (row_count=0)" ออกจาก "ไม่มีภาพ" + เป็น anchor retention + UQ กัน clone ซ้ำ ✅
- เก็บ **canonical 7 คอลัมน์** → generic ทุก source, ตารางเดียว, hash สูตรเดียวกับ unified ✅
- clone จาก **ตาราง ODS ที่ src_view ชี้** (view `src.v_*` ถูกลบแล้ว) + **normalize ที่ clone เอง** (§2.2.1) ✅
- **ลำดับ clone → count → PA → register:** การ์ดถือยอดจาก snapshot ตั้งแต่ยิง PA (ไม่ใช่ ODS สด) ✅
- **clone = INSERT...SELECT เดียว + SNAPSHOT isolation (บังคับ ไม่ optional):** กันอ่านซ้ำ/ข้ามแถวตอนมีคนแก้ ODS ✅
- immutable ต่อ `(cycle, source, company, card_version)`; resend = ภาพใหม่, เก็บเก่าไว้ audit ✅
- merge อ่าน snapshot ของ **card_version ที่ APPROVED** แทน view ล้วน; ตัดสินจาก header ก่อนแตะ rows ✅
- ไม่มี header → **FAILED_NO_SNAPSHOT** ไม่ fallback ODS (รักษาหลักการ) ✅
- ทำบนเส้น **unified** (generic) ไม่แตะ scan_load เดิม ✅
- retention ของ snapshot = **by-lifecycle** (ลบเฉพาะ request ที่จบแล้ว) header-anchored ✅
- 3 จุดที่เคยอ่าน ODS สด (card count / view export / merge) → อ่าน snapshot ทั้งหมด ✅

---

## 13. Validation — ช่องโหว่ที่เจอจากการ cross-check กับโค้ดจริง

ตรวจ design กับไฟล์จริง (`ods_sources.sql`, `unified_load.py`, `snapshot_unified.py`, `callback_app.py`,
`retention_purge.py`, `non_sap_target.sql`). พบประเด็นที่ต้องปิดก่อน implement:

### V1. `src.v_*` view ไม่มีแล้ว — clone อ่านตาราง ODS ตรง (แก้ใน §2.2 / §2.2.1 / §5 แล้ว)
`ods_sources.sql` drop schema `src` และ repoint `src_view` → `dbo.ods_*`. ทุกที่ที่ design พูดว่า
"clone จาก view" ต้องอ่านว่า "clone จากตารางที่ `src_view` ชี้". `merge_one` ปัจจุบันก็อ่าน `src_view`
(ไม่ใช่ view จริง) อยู่แล้ว → snapshot ต้องชี้แหล่งเดียวกันตอน clone.

### V2. ไม่มี view = ไม่มีใคร normalize — clone ต้อง TRIM/CAST เอง (แก้ใน §2.2.1 แล้ว)
contract เดิมให้ view TRIM. เมื่อไม่มี view, ถ้า clone ก็อป ODS ดิบ แล้ว merge hash โดยไม่ TRIM →
ค่าใน snapshot ที่มีช่องว่างท้ายคำจะ hash ต่างจากเดิม → **UPDATE ปลอมรอบแรก**. clone SELECT ต้อง
`LTRIM(RTRIM(...))` + CAST ให้ตรง canonical. (merge hash สูตร design_unified_target §4.1 ไม่ TRIM —
contract ย้ายมาอยู่ที่ clone)

### V3. ค่า result ใหม่ต้องเพิ่มใน CHECK ของ `scan_load_log.result` ก่อน ไม่งั้น INSERT log ล้ม
`target_hr_position.sql` + design_unified §8.1 กำหนด CHECK constraint ของ `result`. ค่าใหม่
`FAILED_NO_SNAPSHOT`, `FAILED_SNAPSHOT_INCOMPLETE` ขึ้นต้นด้วย `FAILED` → เข้า pattern `FAILED[_]%`
ที่ CHECK เดิมอนุญาตอยู่แล้ว → **ไม่ต้องแก้ CHECK** (ตรวจแล้ว: `result LIKE 'FAILED[_]%'` ครอบคลุม).
แก้ §10: ตัดงาน "เพิ่มค่าใน CHECK" ออก เหลือแค่ยืนยันว่า pattern ครอบ (ถ้าตั้งชื่อไม่ขึ้น FAILED ต้องเพิ่ม).

### V4. `snapshot_unified.run_guard` จะ block ภาพที่ merge ไม่สำเร็จ — ถูกต้อง แต่ต้องรู้ผลข้างเคียง
guard ถือว่า result ที่ไม่ใช่ `LOADED/CLOSED/SKIPPED_EMPTY_SOURCE` = ขาด (กลุ่ม B → BLOCKED).
`FAILED_NO_SNAPSHOT` / `FAILED_SNAPSHOT_INCOMPLETE` จะตกกลุ่ม B → snapshot เดือนนั้น BLOCKED
จนกว่าจะส่งการ์ดใหม่/merge สำเร็จ. **ถูกตามเจตนา** (ไม่ freeze ภาพที่ข้อมูลไม่ครบ) — ระบุไว้ไม่ให้
เข้าใจผิดว่าเป็น bug. ไม่ต้องแก้ logic guard.

### V5. `card_version` ต้องอ่านจาก DB (แถว APPROVED) ไม่ใช่จาก callback payload
`callback_app` รับ `card_version` จาก payload (ฝั่ง PA) แล้วส่งให้ `mark_decision` ซึ่งเทียบกับ DB
(stale-card guard). ตอน merge วันที่ 1 **ต้องอ่าน `approval_status.card_version` ของแถวที่ APPROVED**
เป็นตัวเลือกภาพ — ไม่ใช้ค่าจาก payload (payload เชื่อถือไม่ได้ + merge คนละ transaction กับ callback).
`scan_unified._list_loadable` ดึงจาก `approval_status` อยู่แล้ว → เพิ่ม `card_version` ใน SELECT พอ (§5.3).

### V6. retention ของ snapshot เป็น path แยก — เติม tuple ใน `_TARGETS` ไม่พอ
`retention_purge._TARGETS` เป็น whitelist (table, anchor) ที่ลบด้วย `DELETE TOP ... WHERE anchor < cutoff`
ล้วน. snapshot ต้อง (1) join `approval_status` เช็ค lifecycle, (2) ลบ rows ก่อน header ตาม FK.
→ **เขียนเป็นฟังก์ชัน purge แยก** (`_purge_snapshot`) ไม่ยัดเข้า loop `_TARGETS` เดิม. design §8 ระบุ
policy แล้ว แต่ §10 ต้องสื่อว่าเป็น path ใหม่ ไม่ใช่แค่ append tuple.

### V7. FK ต้องตรง — snapshot.source_key ไม่มี FK ไป source_registry (ต่างจาก non_sap_target)
`non_sap_target` มี `FK_nst_source` → `source_registry(source_key)`. snapshot **ไม่ควร**ใส่ FK แบบนั้น
เพราะ snapshot เก็บภาพ ณ อดีต ถ้า source ถูกลบออกจาก registry ภายหลัง FK จะบล็อกการลบ registry
(หรือกันเขียน snapshot ของ source ที่ยังไม่ลงทะเบียน). snapshot FK มีแค่ rows → header (ภายในตัวเอง)
พอ. **ยืนยัน: ไม่ผูก FK ข้ามไป config/registry** (snapshot เป็น point-in-time เก็บเองจบ).

### V8. Prerequisite ที่ยังตรวจไม่ได้ (ต้องเช็กบน DB จริงก่อน deploy)
- **RCSI / ALLOW_SNAPSHOT_ISOLATION เปิดอยู่ไหม** (§9.1 บังคับใช้) — ตรวจ:
  `SELECT is_read_committed_snapshot_on, snapshot_isolation_state FROM sys.databases WHERE name = DB_NAME()`
  ถ้าปิดทั้งคู่ → feature นี้ clone ไม่ปลอดภัย ต้องเปิดก่อน (เป็น ALTER DATABASE ระดับ DBA — flag high-risk)
- **ขนาด ODS จริงต่อ company** — clone เก็บภาพเต็มทุก company ทุกเดือนทุก card_version. ถ้าบริษัท
  ใหญ่มาก (แสนแถว) × 20 source × resend หลายครั้ง → snapshot โตเร็ว. retention by-lifecycle ช่วย
  แต่ควรประเมิน volume ก่อน (prod note, ไม่บล็อก POC).

### สรุป validation
ช่องโหว่ที่ **แก้ในเอกสารแล้ว**: V1, V2 (แก้ §2.2/§2.2.1/§4/§5/§12), V3 (แก้ §10 ด้านล่าง).
ช่องโหว่ที่ **เป็น implementation note** (ไม่เปลี่ยนหลักการ): V5, V6, V7.
ข้อ **ยืนยันว่าถูกแล้ว** (ไม่ใช่ bug): V4.
Prerequisite **ต้องตรวจบน DB จริง**: V8 (RCSI + volume).

---

## 14. ผล Verify บน DB จริง (datatank_thai)

รันจริงกับ Azure SQL หลัง implement (เครื่อง dev เชื่อม DB ได้หลังตั้ง
`DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` — ODBC Driver 18 ต้อง OpenSSL 3.x
ไม่ใช่ 4.x ที่เป็น default บน Homebrew ปัจจุบัน).

### V8 (RCSI) — ผ่าน
`SELECT is_read_committed_snapshot_on, snapshot_isolation_state_desc FROM sys.databases`
→ **RCSI = ON, snapshot_isolation = ON**. `clone_on_send` ใช้ SNAPSHOT isolation ได้ทันที
ไม่ต้องให้ DBA ALTER DATABASE.

### Bug ที่เจอตอน verify + แก้แล้ว
- **error 3951:** ตั้ง `SET TRANSACTION ISOLATION LEVEL SNAPSHOT` หลัง txn เริ่มไม่ได้.
  แก้: ตั้ง isolation ตอน autocommit=True (read idempotent-check/config ก่อน) แล้วค่อย
  autocommit=False เพื่อเริ่ม txn ใต้ snapshot isolation (pattern เดียวกับ snapshot_unified.py).
- **ลำดับ SQL:** `ods_sources.sql` (UPDATE src_view) ต้องรัน **หลัง** `ops_freshness.sql`
  (ที่ ADD คอลัมน์ src_view) — README เดิมสลับลำดับ แก้แล้ว.

### Core requirement (สถานการณ์ VP) — 8/8 PASS
ส่ง v1 (Active) → ลูกค้าแก้ ODS (Resigned + เพิ่มแถว + ลบแถว) → merge จาก snapshot →
target ได้ **ชุด v1 เป๊ะ** (Active, เฉพาะแถวที่ส่งอนุมัติ, ไม่มีแถวที่เพิ่มหลังส่ง).

### Edge cases — 8/8 PASS
- ไม่มี snapshot → FAILED_NO_SNAPSHOT (ไม่ fallback ODS) ✓
- ODS ว่างตอนส่ง (header row_count=0) → SKIPPED_EMPTY_SOURCE ✓ (แยกจากเคสบนได้ด้วย header)
- clone ซ้ำ version เดิม → ALREADY_EXISTS, header ไม่เพิ่ม ✓
- row_count mismatch → FAILED_SNAPSHOT_INCOMPLETE ✓
- resend v1→v2: 2 ภาพแยก, merge หยิบ version ที่ APPROVED ✓

cleanup ทุกเทสต์: ไม่มีขยะค้างใน DB (ยืนยัน COUNT=0 ทุกตาราง). company test ใช้ 9001/9002,
cycle 2099-xx (ไม่ชนข้อมูลจริง).

### ยังไม่ได้ทำ (ต่อได้)
- เทสต์ถาวรใน `tests/` (โปรเจกต์ยังไม่มีโฟลเดอร์ tests) — verify ทำผ่าน sandbox script
  ที่ลบทิ้งแล้ว. ถ้าต้องการ regression ถาวรควรเพิ่ม `tests/test_approval_snapshot.py`.
- `merge_all` (manual, push-file sources ที่ไม่ผ่าน approval) จะได้ FAILED_NO_SNAPSHOT —
  เป็น by-design (source พวกนั้นไม่ควรมาทาง snapshot-on-send) แต่ยังไม่ได้ handle แยก.
