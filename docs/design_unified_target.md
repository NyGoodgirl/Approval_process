# Design (LOCKED): Unified Final Table รวม 20+ source + Canonical Contract + Freshness

> ⚠️ **เอกสารออกแบบฉบับแรก (โครง canonical 7 คอลัมน์ + `src.v_<source_key>`)** — ถูกแทนที่แล้วด้วยโครงแบบ WIDE
> ที่ตารางปลายทางมีคอลัมน์เหมือน `hr` ตรงๆ (ดู **`docs/wide_layout.md`**) ส่วนที่ยังใช้ได้: กฎการ merge,
> cycle guard, closure, freshness และการกันปนด้วย `source_key` ส่วน "canonical contract" และ view `src.v_*`
> ไม่ได้ใช้แล้ว (ไม่มี schema `src` ใน DB)

สถานะ: LOCKED (พร้อมลงมือตามโซน A) ยังไม่เขียนโค้ดจนกว่าจะได้ go
ต่อยอดจาก design_scan_load.md, scan_load.py, snapshot.py
รอบนี้แก้: closed_from_cycle (ตัวเรียก + ตัดรอบ + ข้าม threshold + result CLOSED),
REJECTED/CANCELLED ไม่แตะ source_load_status, collation view vs target, guard อ่านหลังได้ lock,
แก้เล็ก (cycle CHECK เดือน 01-12, merge_queue next_attempt + order, hash TRIM, เทสต์, ลบสัญลักษณ์)

---

## 0. โจทย์

- source 20 กว่าแหล่ง แต่ละแหล่งมี Approval Card ของตัวเอง
- กด Approve การ์ดไหน merge เฉพาะ source นั้น เข้า Final Table เดียวรวมทุก source
- ห้ามปนกัน: merge source A ไม่แตะแถว source B (รวม delete detection)
- 1 (source, company) ไม่เกิน 1 APPROVED ต่อรอบ (เลือกล่าสุด)
- ทุก source หน้าตาเหมือนกันผ่าน canonical contract (map ใน view ต่อ source)
- ตอบ freshness/SLA ได้ว่า source ไหนสด ค้าง ล้ม ปิด
- คำนึงถึง prod แยกโซน A (POC) กับโซน B (prod backlog)

---

## 1. การแบ่ง Schema (สรุปที่เดียว)

- src: view ของแต่ละ source (src.v_<source_key>)
- dbo: non_sap_target (Final Table รวม)
- ops: source_load_status, scan_load_log (แผนย้าย), v_source_freshness, v_source_sla_history
- snapshot: NON_SAP_<yyyyMM> (ภาพรายเดือน)
- approval: config (source_registry, routing_rule) และ state เดิม (approval_status/approval_log)

scan_load_log ปัจจุบันอยู่ approval แผนย้ายไป ops อยู่ในโซน B (รันคู่ขนานระหว่างย้าย)
Power BI: สิทธิ์อ่านเฉพาะ view ใน ops และตารางใน snapshot เท่านั้น (ไม่เห็นตารางทำงาน)

---

## 2. Canonical Contract

ทุก source มี view ชื่อ src.v_<source_key> emit คอลัมน์มาตรฐานชุดเดียว scan อ่านจาก view เท่านั้น

### 2.1 คอลัมน์ canonical ที่ view ต้องมี

- company_code, NVARCHAR(64) CS_AS, เป็น key ไม่เข้า hash, routing value
- business_key, NVARCHAR(128) CS_AS, เป็น key ไม่เข้า hash, id ของ record
- record_name, NVARCHAR(256), เข้า hash, ชื่อ/คำอธิบายหลัก
- record_status, NVARCHAR(64), เข้า hash (ค่า raw), สถานะดิบจาก source
- effective_date, DATE, เข้า hash, วันมีผลเชิงธุรกิจ
- attributes_json, NVARCHAR(MAX), เข้า hash, ส่วนต่างต่อ source (JSON object หรือ NULL)
- source_as_of, DATETIME2(3) เวลาไทย (ICT), ไม่เข้า hash, ข้อมูลต้นทางสดถึงเมื่อไหร่ (NULL ได้)

source_as_of เป็นคอลัมน์ contract ต้องเป็นเวลาไทย (ICT) เหมือนคอลัมน์เวลาอื่นทั้งระบบ (ดู sql/migrate_rename_time_columns.sql) เพราะ ops.v_source_freshness เทียบกับเวลาไทย ถ้า source ให้ไม่ได้ให้ NULL แล้ว scan fallback
ไม่เข้า hash (ไม่งั้นทุกแถว UPDATE ทุกรอบ)

กติกา TRIM (contract): view ต้อง TRIM คอลัมน์ข้อความ (record_name, record_status) ก่อน emit
เพราะ scan ไม่ TRIM ในสูตร hash (ค่าใน target ต้องตรงกับที่ hash) ถ้า view ไม่ TRIM แล้ว source
เปลี่ยนแค่ช่องว่างท้ายคำ ค่าใน target จะไม่อัปเดตให้ตรง ดูตัวอย่างข้อ 2.4

### 2.2 เช็ค contract ก่อน merge (sys.dm_exec_describe_first_result_set) แบบ "มีครบ" ไม่สนลำดับ/ส่วนเกิน

1. type เข้ากันได้ คือชนิดตรงกันและความยาวไม่เกินคอลัมน์ปลายทาง
   (nvarchar(100) ไป nvarchar(128) ผ่าน, nvarchar(200) ไป nvarchar(128) ไม่ผ่านเพราะ truncate)
2. ส่วนเกินผ่านได้เพราะ scan SELECT รายชื่อ canonical ชัดเจนเสมอ (ห้าม SELECT *)
   คอลัมน์เกินใน view บันทึกเป็น warning (source อาจมีข้อมูลที่ควรยกเข้า attributes_json)
3. nullability เช็คจาก describe ไม่ได้ (CAST ใน view รายงาน nullable หมด) NULL ใน key พึ่ง DQ ตอนรัน (ข้อ 4)
4. ถ้า describe_first_result_set เองล้ม (view อ้างตารางที่ถูกลบ) นับเป็น BAD_CONFIG

### 2.3 attributes_json normalize ที่ view ด้วย JSON_OBJECT (scan เป็น set-based SQL ล้วน)

- ใช้ JSON_OBJECT(... ABSENT ON NULL) เพราะ default NULL ON NULL จะได้ "k":null ไม่ตัด key
- CAST ทุกค่าเป็นชนิดตายตัวใน JSON_OBJECT (ถ้า source เปลี่ยน int เป็น decimal(10,2) โดยไม่ CAST
  hash จะเปลี่ยนทั้งตาราง)
- ลำดับ key ตายตัวตามที่เขียนใน view (JSON_OBJECT รักษาลำดับตาม argument ไม่ต้อง sort)
- view รับประกัน: attributes_json เป็น JSON object ที่ valid หรือ NULL
- ห้ามส่ง JSON ดิบจากต้นทางผ่านตรง
- เทสต์บังคับ: รัน view 2 ครั้ง row_hash ต้องเท่ากัน

### 2.4 ตัวอย่าง view HR_POSITION

```sql
CREATE VIEW src.v_HR_POSITION AS
SELECT
    CAST(company_code AS NVARCHAR(64))     AS company_code,
    CAST(position_id  AS NVARCHAR(128))    AS business_key,
    CAST(TRIM(employee_name)   AS NVARCHAR(256)) AS record_name,    -- view TRIM ข้อความ (contract)
    CAST(TRIM(employee_status) AS NVARCHAR(64))  AS record_status,  -- raw ยังไม่ map, TRIM แล้ว
    CAST(effective_date AS DATE)           AS effective_date,
    JSON_OBJECT('cost_center': CAST(cost_center AS NVARCHAR(50)) ABSENT ON NULL) AS attributes_json,
    CAST(NULL AS DATETIME2(3))             AS source_as_of  -- HR ให้ไม่ได้ ใช้ fallback
FROM dbo.hr_position;
```
POC: SOURCE_B, SOURCE_C สร้าง view แบบเดียวกันจากตารางจำลอง

---

## 3. โครง Final Table dbo.non_sap_target

```sql
CREATE TABLE dbo.non_sap_target (
    row_sk          BIGINT IDENTITY(1,1) NOT NULL,
    source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
    company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
    business_key    NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
    record_name     NVARCHAR(256)  NULL,
    record_status   NVARCHAR(64)   NULL,     -- ค่า raw (hash ที่ raw)
    effective_date  DATE           NULL,
    attributes_json NVARCHAR(MAX)  NULL,
    row_hash        VARBINARY(32)  NOT NULL,
    valid_from      DATETIME2(3)   NOT NULL,  -- datetime2 (async merge ได้หลายครั้ง/วัน)
    valid_to        DATETIME2(3)   NULL,
    is_active       BIT            NOT NULL,
    row_state       NVARCHAR(16)   NOT NULL,  -- ACTIVE / DELETED / CANCELLED
    source_system   NVARCHAR(16)   NOT NULL CONSTRAINT DF_nst_ss DEFAULT ('NON_SAP'),
    cycle_id        CHAR(7)        NOT NULL,  -- 'YYYY-MM'
    request_id      NVARCHAR(128)  NOT NULL,
    load_batch_key  NVARCHAR(256)  NOT NULL,
    loaded_at   DATETIME2(3)   NOT NULL,
    source_as_of DATETIME2(3)  NULL,
    deleted_at  DATETIME2(3)   NULL,
    CONSTRAINT PK_non_sap_target PRIMARY KEY (row_sk),
    CONSTRAINT FK_nst_source FOREIGN KEY (source_key)
        REFERENCES approval.source_registry (source_key),
    CONSTRAINT CK_nst_attr_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1),
    CONSTRAINT CK_nst_cycle CHECK (
        cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
        AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12')
);
CREATE UNIQUE INDEX UQ_non_sap_active
    ON dbo.non_sap_target (source_key, company_code, business_key) WHERE is_active = 1;
CREATE INDEX IX_non_sap_scope
    ON dbo.non_sap_target (source_key, company_code, is_active)
    INCLUDE (business_key, row_state, row_hash);
```

Collation: source_key, company_code, business_key ต้องเป็น Latin1_General_100_CS_AS ทุกตาราง
(non_sap_target, ops.source_load_status, scan_load_log, snapshot, merge_queue) และตรงกับ
approval.source_registry/routing_rule ไม่งั้น FK สร้างไม่ผ่านและ view join เจอ collation conflict

cycle_id เป็น CHAR(7) + CHECK format YYYY-MM เดือน 01-12 (กัน '2026-00'/'2026-19'/'202610'
หลุดเข้ามาแล้วเทียบ string ผิดเงียบ) ใช้ CHECK เดียวกันนี้ในทุกตารางที่เก็บ cycle รวม
source_load_status และ merge_queue

### 3.1 Migration collation (โซน A ขั้นแรก)

ต้องเช็กจริงก่อนว่า approval.source_registry.source_key และ routing_rule.(source_key, routing_value)
ปัจจุบันเป็น collation อะไร ถ้าเป็น CI (default Azure SQL) ต้องเปลี่ยนเป็น Latin1_General_100_CS_AS
ซึ่งคอลัมน์เป็น PK/FK ต้อง: drop FK ที่อ้างถึง, drop PK/unique, ALTER COLUMN เปลี่ยน collation,
สร้าง PK/unique/FK ใหม่ เขียนเป็น migration script มีลำดับชัดในโซน A ก่อนสร้าง non_sap_target

ระวัง flow เดิมพัง (คู่ขนาน): การเปลี่ยน routing_value/source_key เป็น CS_AS อาจทำให้ query ของ flow
hr_position_target เดิม (scan_load.py ปัจจุบัน) ที่ join routing_value/source_key กับคอลัมน์ CI ในตารางอื่น
(เช่น approval_status.routing_value, hr_position.company_code) เจอ collation conflict ขัดหลักการ
"คู่ขนาน ไม่รื้อของเดิม" ก่อน migrate ต้อง:
1. ค้น query ทั้งหมดของ flow เดิมที่แตะ routing_rule / source_registry (join routing_value หรือ source_key)
2. ตรวจว่าหลังเปลี่ยน collation จะชนที่ไหน ถ้าชนต้องใส่ COLLATE ในฝั่งใดฝั่งหนึ่งของ join นั้น
3. เพิ่มเทสต์ให้ flow เดิม (test_scan_load.py, test_store_azuresql.py) รันผ่านหลัง migration ก่อนไปต่อ

---

## 4. scan_load.py การเปลี่ยนแปลง

1. อ่านจาก src_view ใน registry (ไม่ map ในโค้ด, SELECT รายชื่อ canonical ชัดเจน ห้าม *)
2. เช็ค contract (describe_first_result_set, กฎ 2.2) ไม่ตรงได้ BAD_CONFIG
3. ลำดับที่จุดเข้า merge ต่อ (source, company) ต้องเป็น: ถือ applock, อ่าน last_cycle_id, ตัดสิน, แล้วจึง merge
   (อ่าน last_cycle_id ก่อนถือ lock ไม่ได้ ไม่งั้นสอง worker ของ (source, company) เดียวกันผ่าน guard พร้อมกัน)
   - cycle guard: ถ้า cycle ของงาน < last_cycle_id ใน source_load_status ไม่ merge จบด้วย
     REJECTED_OLDER_CYCLE เขียนแค่ scan_load_log กับแจ้งเตือน ไม่แตะ source_load_status
   - post_snapshot: ถ้า cycle เป็นรอบล่าสุดแต่ตาราง snapshot ของเดือนนั้นมีแล้ว merge ตามปกติ
     ใส่ flag post_snapshot ใน log กับแจ้งเตือน (ให้คนตัดสินจะ overwrite snapshot ไหม)
     เช็กด้วย OBJECT_ID('snapshot.NON_SAP_' + REPLACE(cycle_id, '-', '')) IS NOT NULL
     (ชื่อตาราง snapshot เป็น NON_SAP_yyyyMM ไม่มีขีด ต้องลบ '-' จาก cycle_id 'YYYY-MM' ก่อน
     ไม่งั้นหาไม่เจอตลอด flag ไม่เคยติด)
4. DQ ตอนรัน: business_key / company_code NULL หรือซ้ำใน view ได้ FAILED_DQ ก่อน merge
5. เติม source_key ใน WHERE ทุก query: update, insert (NOT EXISTS), delete detection และ
   ฐานคำนวณ delete threshold (เปอร์เซ็นต์จาก active ของ source+company นั้น)
6. row_hash คำนวณจุดเดียว (สูตร 4.1) จาก canonical data เท่านั้น
7. upsert ops.source_load_status (ผลสำเร็จ LOADED/SKIPPED_EMPTY_SOURCE/CLOSED) ใน transaction
   เดียวกับ merge+log — เขียนทั้งแถว (last_cycle_id/last_result/last_loaded/source_as_of/active_rows)
   upsert ต้องไม่ถอย last_cycle_id (เขียนเฉพาะเมื่อ cycle ใหม่ มากกว่าหรือเท่าเดิม)
   เขียน source_as_of ทั้งแถว target และแถว log
   **FAILED_* (ข้อมูลผิด/โหลดไม่ได้จริง)**: นอกจาก log แล้ว เขียน source_load_status ด้วย
   (`_mark_attempt_failed`) โดยตั้งแค่ last_result=FAILED_* + last_attempt_at — **ไม่แตะ**
   last_loaded_at/source_as_of/active_rows/last_cycle_id → freshness ขึ้น FAILING แต่ยังเก็บ
   "ครั้งสำเร็จล่าสุด" ไว้ครบ. REJECTED_OLDER_CYCLE/NO_CONFIG ไม่เขียน (ไม่ใช่ความล้มเหลว
   ของข้อมูล target — กัน FAILING ปลอม)
8. merge ล้มแบบ exception (ไม่คาดคิด): transaction rollback แล้วอัปเดต last_attempt_at กับ
   last_result='FAILED_EXCEPTION' แบบ autocommit หลัง rollback (ไม่งั้นโดน rollback ไปด้วย)
9. sp_getapplock ต่อ (source_key, company_code) ระหว่าง merge (กัน worker ชนกันเอง)
10. collation ใน query: scan ต้องใส่ COLLATE Latin1_General_100_CS_AS กับคอลัมน์ key ของ view
    (company_code, business_key) ในทุก join/compare เอง ไม่ฝากไว้กับคนเขียน view เพราะ view ใช้
    CAST ได้ collation default ของ database (ปกติ CI) จะชนกับ target ที่เป็น CS_AS

### 4.1 row_hash สูตร

```sql
HASHBYTES('SHA2_256', CONCAT(
    COALESCE(record_name,   N'<NULL>'), NCHAR(31),
    COALESCE(record_status, N'<NULL>'), NCHAR(31),              -- raw ไม่ใช่ค่า map
    COALESCE(CONVERT(char(10), effective_date, 23), N'<NULL>'), NCHAR(31),
    COALESCE(attributes_json, N'<NULL>')
))
```
- ตัวคั่น NCHAR(31) (unit separator) ไม่ใช่ pipe เพราะ business_key composite หรือข้อความอาจมี pipe
  ทำให้ ('a|','b') กับ ('a','|b') ชน hash
- non-text แปลง style ตายตัว (date เป็น CONVERT(char(10), ..., 23))
- TRIM: ไม่ TRIM ในสูตร hash แต่ให้ view TRIM คอลัมน์ข้อความก่อน (record_name, record_status)
  เพื่อให้ค่าใน target ตรงกับที่ hash (ถ้า hash TRIM แต่ target เก็บค่าไม่ TRIM เปลี่ยนแค่ช่องว่างท้าย
  hash เท่าเดิมแต่ค่าไม่อัปเดต) เป็น contract ของ view
- เข้า hash เฉพาะ canonical data: record_name, record_status (raw), effective_date, attributes_json
  ไม่รวม source_as_of หรือ lineage (ไม่งั้น UPDATE ทุกแถวทุกรอบ)
- เมื่อเพิ่ม status_map (โซน B) ให้ hash ที่ record_status_raw ไม่ใช่ค่าที่ map แล้ว

### 4.2 closed_from_cycle (บริษัทปิด ทำใน POC)

ตัวเรียก: โหมด batch ของ scan_load (ไม่ใช่ path ต่อการ์ด เพราะบริษัทที่ปิดไม่มีการ์ดมา approve)
batch mode วนทุก (source, company) โดย LEFT JOIN source_load_status แล้วเลือกที่
routing_rule.closed_from_cycle <= cycle AND (s.last_result IS NULL OR s.last_result <> 'CLOSED')
แล้วเข้า path เดียวกับ merge (ใช้ซ้ำ applock + scope + delete logic ที่พิสูจน์แล้ว)
โหมด batch นี้ยังใช้เป็น fallback ของ "วันที่ 1 โหลดทั้ง cycle" ได้ด้วย

ต้องเขียน (s.last_result IS NULL OR s.last_result <> 'CLOSED') ไม่ใช่ last_result <> 'CLOSED' เฉย ๆ
เพราะ (source, company) ที่ไม่เคยโหลดมาก่อนจะไม่มีแถวใน source_load_status (last_result = NULL)
เงื่อนไข NULL <> 'CLOSED' ได้ UNKNOWN แถวนั้นจะไม่ถูกเลือกไปปิด และบริษัทที่ตั้ง closed ตั้งแต่
ก่อนเคยโหลดจะไม่ถูกปิดเลย

ทำไม <= cycle ไม่ใช่ = cycle: การปิดพลาดไม่ได้แม้รอบเดียว ถ้ารอบที่ควรปิด batch ไม่ได้รันหรือล้ม
(= cycle จะไม่ปิดอีกเลย) ใช้ <= เพื่อให้ตามเก็บเองในรอบถัดไปจนกว่าจะปิดสำเร็จ

การปิดบริษัทใช้ closed_from_cycle เป็นตัวบอก ต้องคง routing_rule.active = 1 ไว้ (ห้ามตั้ง active = 0)
เพราะทั้ง batch mode (หา "ควรมา"/"ควรปิด"), guard ของ snapshot และ v_source_freshness ล้วน join
routing_rule WHERE active = 1 ถ้าตั้ง active = 0 หลังปิด (source, company) นั้นจะหายจาก freshness
(ไม่เห็นว่า CLOSED) และหายจาก "ควรมา" โดยไม่ผ่านการปิดที่ถูกต้อง ทำให้ freshness กับ guard ขัดกัน

พฤติกรรมเมื่อปิด:
- มาร์ค DELETED ทั้ง scope ของ (source, company) นั้น (ปิด active ทุกแถว + insert แถว DELETED)
- กลไกข้าม threshold: scan_load รับ flag ภายใน is_closing_run (ตั้งเมื่อเข้า path ปิดจาก batch mode)
  เมื่อ is_closing_run เป็น true ให้ bypass delete-threshold guard ของ scope นั้นไปเลย (ไม่ใช่
  เทียบ % แล้วผ่าน แต่ไม่เรียก guard) เพราะการปิด = DELETE ทั้ง scope เกิน threshold เสมอโดยตั้งใจ
  path ปกติ (ไม่ใช่ closing) ยังเรียก guard เหมือนเดิม
- result เป็น CLOSED (เพิ่มใน CHECK ของ scan_load_log.result และ last_result)
- upsert source_load_status.last_result = CLOSED

guard ของ snapshot กับ "ควรมา":
- รอบที่ปิด ยังนับว่า "ควรมา" และต้องมีผลสำเร็จ CLOSED ก่อน snapshot จึงเห็นแถว DELETED ในภาพเดือนที่ปิด
- ตัดออกจาก "ควรมา" เฉพาะเมื่อ closed_from_cycle < cycle AND s.last_result = 'CLOSED' เท่านั้น
  (ใช้เงื่อนไข last_result = 'CLOSED' ที่เป็น true จริงเท่านั้น NULL หรือค่าอื่นถือว่ายังไม่ปิดสำเร็จ
  จึงยังนับว่าควรมา ไม่ให้ snapshot ผ่านทั้งที่ target ยังมี active ของบริษัทที่ปิด)

### 4.3 กันปนข้าม source — merge A ต้องแตะเฉพาะข้อมูลของ A (หลักการสำคัญสุด)

**หลักการ:** เมื่อ merge source A ระบบรับผิดชอบเฉพาะข้อมูลของ A เท่านั้น ทั้ง insert / update /
delete — **ห้ามกระทบ source B และ C** นี่คือสิ่งที่ทำให้รวมหลาย source ลง target เดียวปลอดภัย

บังคับด้วย **2 ชั้น**:

**ชั้นที่ 1 — ทุก query ของ merge scope ด้วย `source_key` เสมอ** (ไม่มี step ไหนตกหล่น):

```sql
-- INSERT: ยัด source_key ของ A ลงแถวใหม่ + เช็กซ้ำเฉพาะใน A
INSERT INTO dbo.non_sap_target (source_key, company_code, business_key, ...)
SELECT @A, s.company_code, s.business_key, ...
FROM <snapshot ของ A> s
WHERE s.company_code = @company
  AND NOT EXISTS (SELECT 1 FROM dbo.non_sap_target t
                  WHERE t.source_key = @A            -- ← เช็กซ้ำเฉพาะ A
                    AND t.company_code = s.company_code
                    AND t.business_key = s.business_key AND t.is_active = 1);

-- UPDATE (close-changed): ปิดเวอร์ชันเก่าเฉพาะของ A
UPDATE t SET is_active = 0, valid_to = @now
FROM dbo.non_sap_target t
INNER JOIN <snapshot ของ A> s ON s.company_code = t.company_code AND s.business_key = t.business_key
WHERE t.source_key = @A AND t.company_code = @company AND t.is_active = 1   -- ← scope A
  AND (t.row_state = 'DELETED' OR t.row_hash <> <hash ของ s>);

-- DELETE detection: "record หาย" ตัดสินโดยเทียบกับ snapshot ของ A เท่านั้น
UPDATE t SET is_active = 0, valid_to = @now
FROM dbo.non_sap_target t
WHERE t.source_key = @A AND t.company_code = @company      -- ← scope A
  AND t.is_active = 1 AND t.row_state = 'ACTIVE'
  AND NOT EXISTS (SELECT 1 FROM <snapshot ของ A> s          -- ← เทียบภาพของ A เท่านั้น
                  WHERE s.company_code = t.company_code AND s.business_key = t.business_key);
```

> จุดอันตรายสุดคือ **delete detection**: คำว่า "record หายจาก source" ต้องเทียบกับ snapshot
> ของ A เท่านั้น. record ของ B/C ที่ไม่อยู่ในภาพของ A จะ **ไม่** ถูกตีความว่า "หาย" จึงไม่โดนลบ —
> เพราะ `WHERE t.source_key = @A` กันไว้ก่อนจะไปถึงการเทียบ

**ชั้นที่ 2 — constraint ที่ระดับ DB มี `source_key` นำหน้า** (กันปนแม้โค้ดพลาด):

```sql
CREATE UNIQUE INDEX UQ_non_sap_active
    ON dbo.non_sap_target (source_key, company_code, business_key) WHERE is_active = 1;
```

`source_key` นำหน้า unique key → A กับ B ใช้ `business_key` เดียวกันได้โดยไม่ชน (เป็นคนละแถว)

**ตรวจสอบ/ยืนยันด้วย query เหล่านี้:**

```sql
-- 1) นับ active ต่อ source — merge A แล้ว ตัวเลขของ B/C ต้องไม่เปลี่ยน
SELECT source_key, COUNT(*) AS active_rows
FROM dbo.non_sap_target WHERE is_active = 1 GROUP BY source_key;

-- 2) หา business_key ที่ซ้ำข้าม source (ต้องอยู่คนละแถว ไม่ใช่ปน) — พิสูจน์ว่า key เดียวกันอยู่ได้
SELECT business_key, COUNT(DISTINCT source_key) AS in_n_sources
FROM dbo.non_sap_target WHERE is_active = 1
GROUP BY business_key HAVING COUNT(DISTINCT source_key) > 1;

-- 3) ดูแถวที่ merge รอบล่าสุดแตะ (load_batch_key = cycle:source:company) — ต้องมี source เดียว
SELECT DISTINCT source_key FROM dbo.non_sap_target
WHERE load_batch_key = '2027-01:SOURCE_A:1000';   -- ต้องได้ SOURCE_A แถวเดียวเท่านั้น
```

**เทสที่ยืนยันหลักการนี้** (ทั้งหมดผ่านบน Azure SQL จริง): `no_cross_insert`, `no_cross_update`,
`no_cross_delete`, `close_scope` ใน `tests/test_unified.py`

---

## 5. Freshness / SLA (schema ops)

### 5.1 ops.source_load_status สถานะล่าสุด (PK (source_key, company_code))

```sql
CREATE TABLE ops.source_load_status (
    source_key   NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NOT NULL,
    company_code NVARCHAR(64)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    last_cycle_id       CHAR(7)      NULL,   -- ไม่ถอยลง
    last_result         NVARCHAR(32) NULL,   -- LOADED / SKIPPED_EMPTY_SOURCE / CLOSED / FAILED_*
    last_loaded_at  DATETIME2(3) NULL,
    last_attempt_at DATETIME2(3) NULL,
    source_as_of    DATETIME2(3) NULL,
    active_rows  INT NULL,
    CONSTRAINT PK_source_load_status PRIMARY KEY (source_key, company_code),
    CONSTRAINT CK_sls_cycle CHECK (last_cycle_id IS NULL OR
        (last_cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
         AND SUBSTRING(last_cycle_id, 6, 2) BETWEEN '01' AND '12'))
);
```
เก็บแค่สถานะล่าสุด ประวัติรายรอบอยู่ใน scan_load_log (ไม่เก็บซ้ำ)
REJECTED_OLDER_CYCLE และ CANCELLED ไม่เขียนลงตารางนี้ (เขียนแค่ log) เพื่อไม่ให้ freshness เป็น FAILING
ทั้งที่ข้อมูลใน target ยังถูกต้องและสด
**แต่ FAILED_* (ข้อมูลผิด: DQ/delete-threshold/snapshot ไม่ครบ/ไม่มี snapshot) เขียน last_result
+ last_attempt_at เพื่อให้ freshness ขึ้น FAILING** — ถ้าไม่เขียน freshness จะค้างค่า OK เดิม
ทั้งที่ merge ล่าสุดล้มจริง (operator อ่าน flag แล้วเข้าใจผิด). last_loaded_at/active_rows ไม่ถูกแตะ
จึงยังแยก "ครั้งสำเร็จล่าสุด" ออกจาก "ครั้งที่ล้ม" ได้

### 5.2 approval.source_registry เพิ่ม/เปลี่ยนคอลัมน์

เพิ่ม:
- src_view NVARCHAR(256) เช่น src.v_SOURCE_B
- expected_refresh_days INT NOT NULL DEFAULT 30
- grace_days INT NOT NULL DEFAULT 0
- delete_threshold_pct DECIMAL(5,2) NULL (ต่อ source, โซน B ใช้เต็ม)
- (routing_rule) closed_from_cycle CHAR(7) NULL พร้อม CHECK format เดียวกับ cycle

คงไว้ (deprecate เมื่อย้าย HR เสร็จ): source_table, id_col, status_col
flow hr_position_target เดิมยังรันคู่ขนาน ยังต้องใช้

### 5.3 ops.v_source_freshness ปัจจุบัน + SLA flag

```sql
CREATE VIEW ops.v_source_freshness AS
SELECT
    r.source_key, r.routing_value AS company_code,
    reg.expected_refresh_days, reg.grace_days,
    s.last_cycle_id, s.last_result, s.last_loaded_at, s.source_as_of, s.active_rows,
    DATEDIFF(DAY, COALESCE(s.source_as_of, s.last_loaded_at), DATEADD(HOUR, 7, SYSUTCDATETIME()))
        AS days_since_fresh,
    CASE
      WHEN s.source_key IS NULL THEN 'NEVER_LOADED'
      WHEN s.last_result = 'CLOSED' THEN 'CLOSED'
      WHEN s.last_result IS NOT NULL
           AND s.last_result NOT IN ('LOADED','SKIPPED_EMPTY_SOURCE','CLOSED') THEN 'FAILING'
      WHEN DATEDIFF(DAY, COALESCE(s.source_as_of, s.last_loaded_at), DATEADD(HOUR, 7, SYSUTCDATETIME()))
           > reg.expected_refresh_days + reg.grace_days THEN 'STALE'
      ELSE 'OK'
    END AS freshness_flag
FROM approval.routing_rule r
JOIN approval.source_registry reg ON reg.source_key = r.source_key
LEFT JOIN ops.source_load_status s
       ON s.source_key = r.source_key AND s.company_code = r.routing_value
WHERE r.active = 1 AND reg.active = 1 AND reg.source_system = 'NON_SAP';
```
- CLOSED: (source, company) ที่ปิดแล้วแสดง CLOSED ไม่กลายเป็น STALE ตลอดไป
- FAILING: last_result ไม่ใช่ LOADED/SKIPPED/CLOSED (โหลดล้มติดกัน แม้ source_as_of ยังในช่วง SLA)
- STALE: คำนวณจาก COALESCE(source_as_of, last_loaded_at) (source ที่ส่ง as_of ไม่ได้ก็เช็กได้)
- expected_refresh_days/grace_days เป็น NOT NULL DEFAULT ใน registry (ไม่ซ่อน ISNULL ใน view)

### 5.4 ops.v_source_sla_history ย้อนหลังรายรอบจาก scan_load_log

แต่ละรอบ: สำเร็จเมื่อไร ช้ากว่ากำหนดกี่วัน ข้อมูล ณ วันไหน (จาก source_as_of ใน log)

---

## 6. Concurrency พึ่ง SNAPSHOT isolation

เงื่อนไข: merge 1 (source,company) + log + upsert source_load_status อยู่ใน transaction เดียว
snapshot (guard + INSERT ใน SNAPSHOT txn) เห็นแต่ละ company เป็น "เสร็จพร้อม log" หรือ "ยังไม่เริ่ม"
เท่านั้น ไม่มีครึ่งทาง ไม่ต้อง block scan
applock ที่เหลือ: (source_key, company_code) ระหว่าง worker, cycle ระหว่าง snapshot
old-cycle และ post_snapshot จัดการที่จุดเข้า merge ใน scan_load (ข้อ 4.3) ทำงานเหมือนกันทุก caller

---

## 7. snapshot.py การเปลี่ยนแปลง

- _TARGET เป็น dbo.non_sap_target, snapshot เขียนลง schema snapshot
- PK snapshot เป็น (source_key, company_code, business_key) ทั้งสาม NOT NULL ใน __tmp
- guard นับ "ควรมา" เป็นคู่ (source_key, routing_value): หาผลล่าสุด, baseline SKIPPED, จัดกลุ่ม alert
  ตัด (source, company) ออกจาก "ควรมา" เฉพาะเมื่อ closed_from_cycle < cycle AND s.last_result = 'CLOSED'
  (last_result = 'CLOSED' เป็น true จริงเท่านั้น NULL/ค่าอื่น = ยังไม่ปิด ยังนับว่าควรมา)
- applock ต่อ cycle (ไม่ใช้ร่วม scan พึ่ง SNAPSHOT isolation)
- 1 ตาราง/เดือน รวมทุก source

## 8. cancel_approval.py

- จำกัดเฉพาะ batch ล่าสุดของ (source, company): cancel ยกเลิกได้เฉพาะ batch ที่เป็นผลล่าสุด
  ของคู่นั้น ห้ามยกเลิก batch ที่ไม่ใช่ล่าสุด (เช่นยกเลิกเดือน 10 หลังเดือน 11 โหลดแล้ว) เพราะ
  compensation จะย้อน target ทับการเปลี่ยนแปลงของเดือน 11 ด้วย ถ้าคำขอที่จะ cancel ไม่ใช่
  load_batch_key ล่าสุดของ (source, company) ใน target ให้ปฏิเสธ (เช่น NOT_LATEST_BATCH)
- ถือ applock (source_key, company_code) เดียวกับ merge ตลอด cancel (compensation + recompute
  ชนกับ merge ที่รันพร้อมกันได้)
- compensation scope ด้วย source_key + load_batch_key (soft-cancel เฉพาะของ source+batch นั้น)
- cancel ย้อน target กลับไปสภาพก่อน batch นั้น source_load_status จึงต้อง recompute ไม่ใช่แค่
  "ไม่เขียน" (ถ้าทิ้งค่าเดิมไว้ view จะโชว์ OK ด้วยวันที่ของข้อมูลที่ไม่มีใน target แล้ว) ที่ถูกคือ ใน
  transaction เดียวกับ compensation:
  1. หาผลสำเร็จล่าสุดใน scan_load_log ของ (source, company) ที่
     - result IN (LOADED, SKIPPED_EMPTY_SOURCE, CLOSED)
     - cycle_id <= cycle ที่กำลัง cancel (ไม่เอา batch ที่ cycle ใหม่กว่า เพราะ cancel จำกัดเฉพาะ
       batch ล่าสุดอยู่แล้ว ผลที่เหลือต้อง cycle เก่ากว่าหรือเท่ากัน) และไม่ใช่ batch ที่กำลัง cancel เอง
     - load_batch_key นั้นไม่มีแถว CANCELLED ใน log (ข้ามทุก batch ที่เคยถูกยกเลิก ไม่ใช่แค่ batch
       ปัจจุบัน ไม่งั้นไปเจอ LOADED ของ batch ที่ cancel ไปแล้ว)
     เรียงเอาแถวล่าสุด (cycle_id มากสุด แล้ว log_id มากสุด)
  2. เขียนทับ source_load_status ทั้งแถว: last_cycle_id, last_result, last_loaded_at, source_as_of
  3. active_rows นับจาก target จริง **หลัง compensation** (SELECT COUNT ใน txn เดียวกัน) ไม่เอาตัวเลขเก่าจาก log
  - ถ้าไม่มีผลสำเร็จก่อนหน้าเลยให้ลบแถว source_load_status นั้น (กลับเป็น NEVER_LOADED)
- ข้อยกเว้นของกฎ "ไม่ถอย last_cycle_id": cancel เป็นกรณีเดียวที่ last_cycle_id ถอยลงได้ (ย้อนเป็นผลก่อนหน้า)
- ผลข้างเคียงที่ต้องการ: approve cycle ที่ถูกยกเลิกซ้ำจะผ่าน cycle guard ได้ (เพราะ last_cycle_id ถอยแล้ว)

## 8.1 scan_load_log เพิ่มคอลัมน์

- source_key (collation CS_AS) guard snapshot หาผลล่าสุดต่อ (source_key, company_code)
- source_as_of ทำ ops.v_source_sla_history
- post_snapshot BIT flag approve ช้าหลังถ่าย snapshot
- result enum ต้องครบ (ปรับ CHECK constraint ให้ครอบทุกค่าที่เขียนจริง ไม่งั้น INSERT log fail):
  เดิม LOADED, SKIPPED_EMPTY_SOURCE, SUPERSEDED, NO_CONFIG, BAD_CONFIG, DRY_RUN,
  FAILED_* (LIKE 'FAILED[_]%'), SNAPSHOT, SNAPSHOT_SKIPPED, SNAPSHOT_BLOCKED, SNAPSHOT_FAILED
  เพิ่มรอบนี้ REJECTED_OLDER_CYCLE, FAILED_DQ, CLOSED, CANCELLED, NOT_LATEST_BATCH

### 8.2 cancel เขียนแถว log CANCELLED (จำเป็นต่อ recompute chain)

cancel ต้องเขียนแถว result = CANCELLED ลง scan_load_log (source_key, company_code, cycle_id,
load_batch_key ที่ยกเลิก) ใน transaction เดียวกับ compensation
เพราะ recompute ของ cancel ครั้งถัดไป (ข้อ 8 ย่อย 1) ใช้ "load_batch_key ที่ไม่มีแถว CANCELLED ใน log"
เป็นตัวข้าม batch ที่ยกเลิกแล้ว ถ้า cancel ไม่เขียนแถว CANCELLED การข้ามจะไม่ทำงาน (recompute
จะไปเจอ LOADED ของ batch ที่ cancel ไปแล้ว)
NOT_LATEST_BATCH (cancel ที่ถูกปฏิเสธ) ก็เขียนลง log เพื่อ audit แต่ไม่ถือเป็น CANCELLED (ไม่ย้อน target)

---

## 9. เทสต์ที่ต้องมี (POC)

- merge source A ไม่แตะแถว B และ C (insert, update, delete)
- delete ของ A ไม่ลบของ B
- ปิด (source A, company X) ไม่แตะ (source B, company X)
- snapshot ของรอบที่ปิดมีแถว DELETED ของบริษัทนั้น
- การปิดผ่านแม้เกิน delete threshold
- source โหลดสำเร็จไม่มีแถวเปลี่ยน ได้ OK (ไม่ error)
- approve cycle เก่าหลัง cycle ใหม่ ได้ REJECTED_OLDER_CYCLE
- REJECTED_OLDER_CYCLE ไม่ทำให้ freshness เป็น FAILING (source_load_status ไม่ถูกแตะ)
- approve รอบล่าสุดหลังถ่าย snapshot แล้ว merge สำเร็จและ log มี post_snapshot = 1
- cancel แล้ว freshness สะท้อนข้อมูลก่อน batch (source_load_status recompute เป็นผลสำเร็จก่อนหน้า
  หรือกลับเป็น NEVER_LOADED ถ้าไม่มี) และ approve cycle เดิมซ้ำผ่าน cycle guard ได้
- รอบปิดที่พลาด (batch ไม่รัน/ล้ม) ถูกตามเก็บในรอบถัดไป (closed_from_cycle <= cycle AND last_result<>CLOSED)
- ปิดบริษัทที่ไม่เคยโหลดมาก่อน (ไม่มีแถวใน source_load_status, last_result NULL) ต้องถูกปิดได้ (ผ่าน IS NULL)
  และ snapshot หลังปิดสำเร็จต้องไม่บล็อกตลอดไป
- cancel ข้ามทุก batch ที่เคยถูกยกเลิก: batch X cancel แล้ว + cancel batch Y วันนี้ ต้อง recompute
  ไปเป็นผลสำเร็จก่อน X (ไม่ใช่ LOADED ของ X) และ active_rows ตรงกับ target จริงหลัง compensation
- cancel batch ที่ไม่ใช่ล่าสุดของ (source, company) ถูกปฏิเสธ (NOT_LATEST_BATCH)
- flow เดิม (test_scan_load.py, test_store_azuresql.py) รันผ่านหลัง migration collation
- NULL ใน attributes ไม่ปรากฏเป็น key ใน attributes_json
- source last_result ไม่ใช่ LOADED ได้ FAILING, as_of เกิน SLA ได้ STALE, ไม่เคยโหลดได้ NEVER_LOADED,
  ปิดแล้วได้ CLOSED
- view ผิด contract (type ยาวเกิน, ขาดคอลัมน์, describe ล้ม) ได้ BAD_CONFIG
- view ที่ collation ต่างจาก target (CI) ต้อง merge ได้ถูกต้อง (scan ใส่ COLLATE เอง)
- รัน view 2 ครั้ง row_hash เท่ากัน
- snapshot guard ต่อคู่ (source, company) ขาด source ใด ได้ BLOCKED
- merge+log+status ใน txn เดียว (snapshot ไม่เห็นครึ่งทาง)

---

## โซน A (POC ทำตอนนี้)

migration collation (3.1) ก่อน, non_sap_target, src.v_* (3 source), scope source_key ทุก op,
canonical contract check, row_hash ใหม่, ops.source_load_status, v_source_freshness,
v_source_sla_history, cycle guard (old-cycle/post_snapshot ที่จุดเข้า merge), closed_from_cycle
(batch mode + CLOSED), snapshot ปรับ PK/guard, cancel scope, เทสต์ข้อ 9 merge แบบ sync (รันมือ/callback เรียกตรง)

---

## โซน B (PROD backlog เลื่อน พร้อมเหตุผล)

### B1. Async merge_queue (ออกแบบระดับทำได้เลย)

เลื่อนเพราะ POC พิสูจน์กันปน + cycle guard แบบ sync ก่อน async คือเปลี่ยนแค่คนเรียก (logic อยู่ scan_load แล้ว)

> หมายเหตุ: ตาราง `ops.merge_queue` นี้เป็น **ดีไซน์ที่ยังไม่ได้ implement** (ไม่มีใน DB และไม่มีโค้ดอ่าน/เขียน) เวลาในดีไซน์ใช้เวลาไทย (ICT) เหมือนทั้งระบบ

```sql
CREATE TABLE ops.merge_queue (
    queue_id      BIGINT IDENTITY PRIMARY KEY,
    source_key    NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NOT NULL,
    company_code  NVARCHAR(64)  COLLATE Latin1_General_100_CS_AS NOT NULL,
    cycle_id      CHAR(7)       NOT NULL,
    request_id    NVARCHAR(128) NOT NULL,
    state         NVARCHAR(16)  NOT NULL,   -- PENDING/RUNNING/DONE/FAILED/REJECTED
    attempts      INT NOT NULL DEFAULT 0,
    max_attempts  INT NOT NULL DEFAULT 5,
    next_attempt_at DATETIME2(3) NOT NULL DEFAULT DATEADD(HOUR, 7, SYSUTCDATETIME()),  -- backoff
    locked_by     NVARCHAR(128) NULL,
    locked_at DATETIME2(3)  NULL,       -- กู้งานค้าง RUNNING
    last_error    NVARCHAR(2000) NULL,
    enqueued_at DATETIME2(3) NOT NULL DEFAULT DATEADD(HOUR, 7, SYSUTCDATETIME()),
    updated_at  DATETIME2(3) NOT NULL DEFAULT DATEADD(HOUR, 7, SYSUTCDATETIME()),
    CONSTRAINT UQ_merge_queue_req UNIQUE (request_id),
    CONSTRAINT CK_mq_cycle CHECK (
        cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
        AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12')
);
```
- state machine: PENDING ไป RUNNING ไป (DONE | FAILED | REJECTED)
- dequeue: UPDATE TOP ไม่รองรับ ORDER BY ต้องเขียนเป็น CTE ที่ SELECT TOP(1) ... WITH
  (UPDLOCK, READPAST, ROWLOCK) ... ORDER BY แล้ว UPDATE ผ่าน CTE พร้อม OUTPUT เช่น:
  ```sql
  WITH cte AS (
      SELECT TOP(1) * FROM ops.merge_queue WITH (UPDLOCK, READPAST, ROWLOCK)
      WHERE state='PENDING' AND next_attempt_at <= DATEADD(HOUR, 7, SYSUTCDATETIME())
        -- กันข้ามลำดับคู่เดียวกัน: ห้ามหยิบถ้าคู่ (source,company) เดียวกันมีงาน RUNNING
        -- หรือมี PENDING ที่ cycle เก่ากว่า (ต้องทำรอบเก่าก่อน)
        AND NOT EXISTS (SELECT 1 FROM ops.merge_queue q2
            WHERE q2.source_key = merge_queue.source_key
              AND q2.company_code = merge_queue.company_code
              AND (q2.state='RUNNING'
                   OR (q2.state='PENDING' AND q2.cycle_id < merge_queue.cycle_id)))
      ORDER BY cycle_id, enqueued_at)
  UPDATE cte SET state='RUNNING', locked_by=@worker, locked_at=DATEADD(HOUR, 7, SYSUTCDATETIME())
  OUTPUT inserted.*;
  ```
  เหตุผล NOT EXISTS: READPAST ทำให้ ORDER BY ไม่พอรับประกันลำดับ ถ้า worker1 ถืองานเดือน 10 ของคู่
  (A,X) อยู่ worker2 จะข้ามไปหยิบเดือน 11 ของคู่เดียวกัน ถ้าเดือน 11 ได้ applock ก่อน เดือน 10 จะโดน
  REJECTED_OLDER_CYCLE ทั้งที่ควร merge ตามลำดับ เงื่อนไขนี้บังคับทำรอบเก่าก่อนต่อคู่
- retry: FAILED + attempts < max ตั้ง next_attempt_at = now + backoff แล้วรีคิว PENDING
  attempts ถึง max คา FAILED แจ้งเตือน
- กู้งานค้าง: RUNNING ที่ locked_at เก่ากว่า X นาที (worker ตาย) reset เป็น PENDING
- REJECTED = cycle guard ปฏิเสธ (old-cycle) ไม่ retry
- เทสต์โซน B: สอง worker กับงานต่างรอบของคู่ (source, company) เดียวกัน ต้อง merge ตามลำดับรอบ
  (เดือนเก่าก่อนเดือนใหม่) ไม่ว่า worker ตัวไหนหยิบก่อน (ยืนยันเงื่อนไข NOT EXISTS ใน dequeue)

### B2. รายการที่เลื่อน (ระดับการตัดสิน + เหตุผล)

- status_map + record_status_raw + flag UNMAPPED: map สถานะต่อ source ที่ config, hash ที่ raw
  เลื่อนเพราะยังไม่รู้ค่าจริง 20 source POC ใช้ raw ไปก่อน
- delete_threshold_pct ต่อ source: เพิ่ม column แล้ว (5.2) ใช้เต็มใน prod POC ใช้ค่า default global
- contract_version ใน registry: เวอร์ชัน contract ต่อ source กัน breaking change POC มี contract เดียว
- clustered index (source_key, company_code, business_key, valid_from) + retention แถวประวัติ:
  จัด physical + ลบประวัติเก่าตาม policy ต้องรู้ volume จริงก่อน tune
- managed identity แยกต่อหน้าที่ (scan/snapshot/BI read): least-privilege POC ใช้ sqladmin เดียว
- monitoring/alert (FAILING/STALE/CLOSED/queue stuck): ต่อ v_source_freshness + queue เข้า alert
  ต้องมี data จริงก่อนตั้ง threshold
- migration script + config เป็นไฟล์ (ไม่ hardcode): registry/routing seed จากไฟล์ versioned POC seed ตรง
- แผนย้าย HR ไป non_sap_target: สร้าง src.v_HR_POSITION, backfill, คำนวณ row_hash ใหม่
  (สูตรใหม่ต่างจาก hr_position_target เดิม ไม่งั้น merge รอบแรก UPDATE ทุกแถว), รันคู่ขนานตรวจผลตรงกัน, แล้วตัด
  ของเดิมทำงานอยู่ ห้ามพัง

---

## 10. หลักการสรุป

- source_key ใน key + scope ทุก op: รวม 20 source ไม่ปน (โดยเฉพาะ delete)
- canonical contract ผ่าน view + JSON_OBJECT ABSENT ON NULL + CAST: เพิ่ม source ไม่แก้โค้ด merge, hash นิ่ง
- row_hash NCHAR(31) คั่น + canonical เท่านั้น + raw status + TRIM ที่ view: ไม่ชน ไม่ UPDATE ปลอม
- cycle_id CHAR(7)+CHECK + cycle guard หลังได้ applock: กัน cycle เก่าทับใหม่ (async-safe)
- REJECTED ไม่แตะ status, cancel recompute status จาก log: freshness สะท้อนข้อมูลที่อยู่ใน target จริง
- closed_from_cycle ผ่าน batch mode (<= cycle AND last_result<>CLOSED ตามเก็บได้) + ตัดออกที่
  < cycle AND CLOSED แล้ว: บริษัทปิดจัดการใน POC ไม่พลาดรอบ ไม่กระทบรอบที่ปิดเอง
- SNAPSHOT isolation + txn เดียว: snapshot consistent ไม่ block scan
- scan ใส่ COLLATE เองในทุก query: กัน view (CI) ชน target (CS_AS)
- schema แยกชัด Power BI อ่านเฉพาะ ops/snapshot: สิทธิ์สะอาด
- คู่ขนาน ไม่รื้อ hr_position_target: ระบบปัจจุบันไม่พัง
