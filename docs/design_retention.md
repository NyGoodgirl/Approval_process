# Design: Retention — เก็บ append table ไว้ 1 ปี

> concept = ล้างแถวเก่าของตาราง **append-only** (log/audit) ที่โตไม่หยุด ให้เหลือ **≤ 1 ปี**
> โดย **ไม่แตะ state ที่ยังมีชีวิต** (approval_status / non_sap_target / snapshot)

---

## 0. ปัญหา & ขอบเขต

ระบบมีตารางที่ **โตทุกวัน/ทุกรอบ** และ "ไม่มีวันหด" เพราะเป็น log/audit แบบ append-only:

| ตาราง | 1 แถว = | โตเมื่อ | คอลัมน์เวลา (anchor) |
|---|---|---|---|
| `approval.scan_load_log` | 1 operation (merge/closure/snapshot) | ทุกรอบ scan + ทุก snapshot | `finished_at` |
| `approval.approval_log` | 1 callback event (idempotency) | ทุกครั้งที่ user กดอนุมัติ | `received_at` |

ปล่อยไว้นาน ๆ → ตารางบวม, index โต, query ช้า, ค่า storage เพิ่ม. POC นี้ data เยอะไม่พอให้เจ็บ
แต่ production (20+ source × หลายบริษัท × รายเดือน + callback ทุกใบ) โตเร็ว → ต้องมี retention

**ขอบเขต retention นี้ (lock):**
- เก็บ **สูงสุด 365 วันล่าสุด** (ปรับได้ด้วย config `RETENTION_DAYS`, default 365)
- ล้างเฉพาะ 2 ตาราง append-only ข้างบน — **ไม่แตะ**:
  - `approval_status` = state machine ที่ยังมีชีวิต (บางใบ PENDING ข้ามปี, บางใบ APPROVED ยังไม่โหลด)
  - `non_sap_target` = ข้อมูลที่อนุมัติแล้ว + version history (audit/ย้อนได้ ต้องเก็บ)
  - `NON_SAP_<yyyyMM>` snapshot = freeze สิ้นเดือน (เก็บเพื่อตรวจย้อนหลัง — retention ของ snapshot เป็นอีกนโยบาย)
  - config tables (registry/routing/field_map) = ไม่ใช่ append-only

---

## 1. ทำไมปลอดภัยที่จะลบ (safety rationale)

**`scan_load_log`** = audit trail ล้วน ไม่มี FK ชี้เข้ามา (PK = `log_id` IDENTITY, ไม่มีใครอ้าง)
- view `ops.v_source_sla_history` อ่านมันเพื่อทำประวัติ SLA — ลบแถวเก่า = ประวัติ SLA สั้นลงเท่านั้น
  (ไม่พัง เพราะ view เป็น read ล้วน) · `ops.source_load_status` เก็บ **ค่าล่าสุด** แยกต่างหาก (ไม่กระทบ)
- ลบแถว log อายุ > 1 ปี = เสียแค่ความสามารถ "ย้อนดู log เก่ากว่า 1 ปี" ซึ่งเป็นสิ่งที่ retention ยอมแลก

**`approval_log`** = idempotency + audit ของ callback (PK = `event_id`)
- หน้าที่ idempotency = "event_id เดิมยิงซ้ำ ไม่ประมวลซ้ำ". callback ยิงซ้ำ **ข้ามปี** แทบเป็นไปไม่ได้
  (Power Automate retry เป็นหลักนาที/ชั่วโมง) → ลบ audit อายุ > 1 ปี ไม่ทำลาย idempotency จริง
- ไม่มี FK บังคับจาก status → audit (ความสัมพันธ์เป็น logical ผ่าน cycle_id/request_id) → ลบได้อิสระ

> ⚠️ ถ้า compliance ต้องเก็บ audit > 1 ปี → **archive ก่อนลบ** (ดู §5 ตัวเลือก archive)
> POC default = ลบตรง ๆ (hard delete) เพราะยังไม่มีข้อกำหนด compliance

---

## 2. Anchor — ใช้คอลัมน์เวลาไหนตัด

| ตาราง | anchor | cutoff | ลบเมื่อ |
|---|---|---|---|
| `scan_load_log` | `finished_at` | `now - RETENTION_DAYS` | `finished_at < cutoff` |
| `approval_log` | `received_at` | `now - RETENTION_DAYS` | `received_at < cutoff` |
| `approval_snapshot_header` (+ `approval_snapshot`) | `captured_at` | `now - RETENTION_DAYS` | `captured_at < cutoff` **และ** คำขอจบ lifecycle แล้ว |

- เทียบเป็น **เวลาไทย (ICT)** ตลอด (คอลัมน์เหล่านี้เก็บ ICT อยู่แล้ว) · ใช้ strict `<` (เก็บวันขอบไว้)
- `cutoff = DATEADD(DAY, -@days, DATEADD(HOUR, 7, SYSUTCDATETIME()))` คำนวณฝั่ง SQL (ไม่พึ่ง clock ของ client)
- **snapshot ลบตาม lifecycle ไม่ใช่เวลาอย่างเดียว:** ลบเฉพาะ header ที่ request จบแล้ว
  (`approval_status.status` เป็น REJECTED / EXPIRED หรือ APPROVED + `load_status = LOADED`) ส่วน PENDING
  และ APPROVED ที่ยังไม่ LOADED เก็บไว้เพราะ merge ยังต้องใช้ ลบ rows ก่อน header (ตาม FK)
  join `approval_status` ต้องระบุ `COLLATE Latin1_General_100_CS_AS` ทั้ง `cycle_id` และ `request_id`
  เพราะ `approval_snapshot_header.cycle_id` เป็น `Thai_CI_AS` ส่วน `approval_status.cycle_id` เป็น CS_AS

---

## 3. วิธีลบ — batched delete (กัน lock/log บวม)

ลบทีเดียวเป็นล้านแถว = transaction log บวม + lock escalation + blocking. จึงลบ **เป็นก้อน**:

```
loop:
  DELETE TOP (@batch_size) FROM <table> WHERE <anchor> < @cutoff;
  ถ้า @@ROWCOUNT = 0 -> break
  (แต่ละ batch = transaction สั้น ของมันเอง; commit ก่อนรอบถัดไป)
```

- `@batch_size` default 5000 (ปรับผ่าน `--batch-size` / env) — เล็กพอไม่ escalate lock, ใหญ่พอไม่ช้า
- ไล่ลบจนหมด (loop จน rowcount=0) · มี `--max-batches` กันวนไม่รู้จบ (default ไม่จำกัด = 0)
- **dry-run**: นับ `COUNT(*)` ที่เข้าเกณฑ์ (ไม่ลบ) → บอกว่าจะลบกี่แถวต่อตาราง

**ทำไมไม่พึ่ง index:** anchor ทั้งสอง (`finished_at`, `received_at`) อยู่ใน index แล้ว
- `scan_load_log` → `IX_scan_load_log_cycle (cycle_id, finished_at)` ช่วย range scan ได้บางส่วน
- `approval_log` → ยังไม่มี index บน `received_at` → **เพิ่ม index** (ดู §4) ให้ batched
  delete ไม่ full-scan ทุกรอบ

---

## 4. Schema change — index ช่วย retention (idempotent)

เพิ่ม nonclustered index บน anchor ของ audit (scan_load_log มี IX ครอบ finished_at แล้ว):

```sql
-- ช่วย DELETE ... WHERE received_at < cutoff ให้ seek แทน scan
CREATE INDEX IX_log_received_at
    ON [approval].[approval_log] (received_at);
```

> ไฟล์: `sql/retention.sql` (IF NOT EXISTS — รันซ้ำได้)

---

## 5. ตัวเลือก archive ก่อนลบ (production, ยังไม่ทำใน POC)

ถ้าต้องเก็บ > 1 ปีเพื่อ compliance แต่ไม่อยากให้ตาราง hot บวม:
1. **archive table ในคนละ schema** (`archive.scan_load_log_YYYY`) → `INSERT ... SELECT` ก่อน DELETE
2. **export ออก blob** (Parquet/CSV) ผ่าน job แยก → DELETE ต้นทาง
3. **Azure SQL ledger / external table** สำหรับ cold storage

POC เลือก **hard delete** (ง่าย, ไม่มีข้อกำหนด compliance). โค้ดเผื่อ hook `--archive` ไว้ได้ทีหลัง
(ตอนนี้ยังไม่ใส่ กัน over-engineer)

---

## 6. ไฟล์ที่สร้าง / แก้

| ไฟล์ | หน้าที่ |
|---|---|
| `sql/retention.sql` | เพิ่ม index ช่วย retention (idempotent) |
| `src/retention_purge.py` | batched delete 2 ตาราง + dry-run + config วัน/batch + สรุปผล |
| `run/retention.ps1` | wrapper รันมือ (เหมือน run/*.ps1 ตัวอื่น) |
| `scheduler/run_daily_retention.ps1` | wrapper สำหรับ Task Scheduler (log ลง scheduler/logs) |
| `scheduler/register_tasks.ps1` | (แก้) เพิ่ม task `ApprovalRetentionDaily` |

---

## 7. ตารางเวลา (schedule)

| งาน | ความถี่ | เวลา | เหตุผล |
|---|---|---|---|
| retention purge | รายวัน | 04:00 (หลัง unified 03:00) | รันเบา ๆ ทุกวัน → แต่ละวันลบนิดเดียว (ไม่สะสมเป็นก้อนใหญ่รายปี) |

> รายวันดีกว่ารายเดือน: ลบทีละน้อย = transaction log นิ่ง, ไม่มี spike. ตั้ง **หลัง** unified
> เพื่อไม่ชนกับการเขียน scan_load_log รอบวันที่ 1

---

## 8. Guard / ความปลอดภัย

- **ไม่แตะ status/target/snapshot** — hard-code เฉพาะ 2 ตาราง append-only (whitelist ในโค้ด)
- **strict `<` cutoff** — ไม่ลบแถวที่อายุ = ขอบพอดี
- **batched + short transaction** — rollback ได้ทีละก้อน, ไม่ lock ทั้งตาราง
- **dry-run default-friendly** — scheduler รัน real, คนทดสอบด้วย `-DryRun` ได้ก่อน
- **RETENTION_DAYS มี floor** — โค้ดปฏิเสธถ้า < 30 วัน (กันตั้งพลาดเป็น 1 แล้วล้างเกือบหมด)
- **log ผลทุกครั้ง** — จำนวนแถวที่ลบต่อตาราง + cutoff ที่ใช้ (ไปอยู่ scheduler/logs)

---

## 9. สรุปการตัดสินใจ

- retention = **365 วัน** (config, floor 30) · anchor = `finished_at` / `received_at` ✅
- ลบเฉพาะ **append-only** (`scan_load_log`, `approval_log`) — ไม่แตะ state/target/snapshot ✅
- **batched delete** (TOP N, loop จนหมด) — กัน log/lock บวม ✅
- เพิ่ม **index บน received_at** (scan_load_log มีแล้ว) ✅
- schedule **รายวัน 04:00** หลัง unified ✅
- hard delete (POC) · archive เป็น prod option เผื่อ compliance ✅
