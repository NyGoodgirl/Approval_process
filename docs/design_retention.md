# Design: Retention — เก็บ log และ snapshot ตอนส่งการ์ดไว้ 1 ปี

> concept = ล้างแถวเก่าของตารางที่โตไม่หยุด ให้เหลือ **≤ 1 ปี** โดย **ไม่แตะ state ที่ยังมีชีวิตและข้อมูลที่อนุมัติแล้ว**
> ไฟล์: `src/retention_purge.py` (รายวัน 04:00 ผ่าน `scheduler/run_daily_retention.ps1`)
> **สถานะ:** ปิดไว้ ยังไม่ผ่านการทดสอบ — `register_tasks.ps1` ไม่ลงทะเบียน `ApprovalRetentionDaily` โดยค่าเริ่มต้น (เปิดด้วย `-EnableRetention` เมื่อพร้อม) โค้ดและ `--dry-run` ยังใช้ได้ด้วยมือ

---

## 0. ขอบเขต

| ตาราง | 1 แถว = | anchor | กติกาลบ |
|---|---|---|---|
| `approval.scan_load_log` | 1 operation (merge / closure / snapshot) | `finished_at` | `finished_at < cutoff` |
| `approval.approval_log` | 1 callback event (idempotency + audit) | `received_at` | `received_at < cutoff` |
| `approval.approval_snapshot_header` + แถวใน `approval.approval_snapshot_non_sap` / `approval_snapshot_sap` (และ `approval.approval_snapshot` แบบ 7 คอลัมน์ของ legacy) | ภาพข้อมูลตอนส่งการ์ด 1 ใบ (ต่อ `card_version`) | `captured_at` ของ header | `captured_at < cutoff` **และ** คำขอจบ lifecycle แล้ว |

- cutoff = เวลาปัจจุบัน (ICT) − `RETENTION_DAYS` คำนวณฝั่ง SQL `DATEADD(DAY, -@days, DATEADD(HOUR, 7, SYSUTCDATETIME()))` เทียบแบบ **`<`** (แถวที่อายุพอดีขอบไม่ถูกลบ)
- default 365 วัน: ตั้งด้วย `--days` หรือ env `RETENTION_DAYS`. **ต่ำกว่า 30 วัน → ปฏิเสธ** (`SystemExit`, กันตั้งพลาด)

**ไม่แตะ** (hard-code เป็น whitelist ในโค้ด):
- `approval.approval_status` — state machine ของการ์ด (PENDING/APPROVED ข้ามปีได้ และเป็นหลักฐานว่าใครอนุมัติ)
- `dbo.non_sap_target`, `dbo.sap_target` — ข้อมูลที่อนุมัติแล้วพร้อมประวัติเวอร์ชัน
- `dbo.NON_SAP_<yyyyMM>`, `dbo.SAP_<yyyyMM>` — snapshot รายเดือน (นโยบายเก็บเป็นอีกเรื่อง; retention นี้ไม่ลบ)
- ตาราง config (`source_registry`, `routing_rule`, `routing_rule_history`), `ops.source_load_status`

---

## 1. ทำไมปลอดภัยที่จะลบ

**`scan_load_log`** = audit trail ล้วน ไม่มี FK ชี้เข้า. `ops.v_source_sla_history` อ่านจากมัน — ลบแถวเก่า = ประวัติ SLA สั้นลงเท่านั้น (view เป็น read ล้วน).
สถานะล่าสุดอยู่ที่ `ops.source_load_status` แยกต่างหาก ไม่กระทบ

**`approval_log`** = idempotency + audit ของ callback (PK `event_id`). callback ซ้ำข้ามปีไม่เกิดขึ้นจริง (Power Automate retry เป็นหน่วยนาที/ชั่วโมง)
ไม่มี FK จาก status ไปหา log (ความสัมพันธ์ logical ผ่าน `cycle_id`/`request_id`)

**snapshot ตอนส่งการ์ด** — merge วันที่ 1 อ่านจาก snapshot ของ `card_version` ที่ถูก APPROVE จึงห้ามลบก่อนโหลด. ลบเฉพาะ header ที่คำขอ "จบแล้ว" เท่านั้น (§2)

> ถ้า compliance ต้องเก็บ audit > 1 ปี ให้ archive ก่อนลบ (§5). ปัจจุบันเป็น hard delete

---

## 2. Snapshot: ลบตาม lifecycle ไม่ใช่เวลาอย่างเดียว

header ถูกลบเมื่อ `captured_at < cutoff` **และ** มีแถว `approval_status` ของ (`cycle_id`, `request_id`) เดียวกันที่

- `status IN ('REJECTED','EXPIRED')` หรือ
- `status = 'APPROVED'` และ `load_status = 'LOADED'`

ดังนั้น **ไม่ถูกลบ**: การ์ด `PENDING`, `APPROVED` ที่ `load_status` ไม่ใช่ `LOADED` (ยังไม่โหลด, `FAILED`, `SKIPPED_EMPTY_SOURCE`, `SUPERSEDED`, `SKIPPED_OLDER_CYCLE`), และ header ที่ไม่มีแถว `approval_status` ตรงกัน

ลำดับลบต่อก้อน (header ละ batch, commit ต่อก้อน): เลือก `TOP (batch)` header id → ลบแถวใน `approval_snapshot` (7 คอลัมน์) → ลบแถวใน `approval_snapshot_non_sap` / `approval_snapshot_sap`
(เฉพาะตารางที่มีจริง) → ลบ header (ตาม FK)

join กับ `approval_status` ต้องระบุ `COLLATE Latin1_General_100_CS_AS` ทั้ง `cycle_id` และ `request_id`
เพราะ `approval_snapshot_header.cycle_id` เป็น `Thai_CI_AS` ส่วน `approval_status.cycle_id` เป็น CS_AS (ไม่ระบุ = collation conflict ทำให้งานล้ม; เคยเกิดและแก้แล้ว)

---

## 3. วิธีลบ — batched delete (กัน lock/log บวม)

```
loop:
  DELETE TOP (@batch_size) FROM <table> WHERE <anchor> < <cutoff>;
  commit
  ถ้า rowcount <= 0 -> break
```

- `--batch-size` (หรือ env `RETENTION_BATCH_SIZE`) default 5000, ต้อง ≥ 1
- `--max-batches N` จำกัดจำนวน batch ต่อตาราง (0 = ไม่จำกัด, ลบจนหมด)
- `--dry-run` นับ `COUNT(*)` ที่เข้าเกณฑ์ ไม่ลบ (snapshot นับเป็นจำนวน header)
- สรุปผล: ต่อตาราง `matched` / `deleted` / `batches` + รวม; exception ที่ไม่คาดคิด → exit 1

---

## 4. Index ช่วย retention (`sql/retention.sql`, รันซ้ำได้)

| index | ตาราง.คอลัมน์ |
|---|---|
| `IX_log_received_at` | `approval_log (received_at)` |
| `IX_scan_load_log_finished_at` | `scan_load_log (finished_at)` |

---

## 5. ตัวเลือก archive ก่อนลบ (ยังไม่ทำ)

ถ้าต้องเก็บ > 1 ปีเพื่อ compliance: archive table คนละ schema (`INSERT ... SELECT` ก่อน `DELETE`), export ออก blob (Parquet/CSV), หรือ Azure SQL ledger / external table.
โค้ดปัจจุบันไม่มี option `--archive`

---

## 6. ไฟล์ที่เกี่ยวข้อง

| ไฟล์ | หน้าที่ |
|---|---|
| `sql/retention.sql` | index ช่วย retention (idempotent) |
| `src/retention_purge.py` | batched delete + dry-run + summary |
| `run/retention.ps1` | wrapper รันมือ (มี `-DryRun`) |
| `scheduler/run_daily_retention.ps1` | wrapper สำหรับ Task Scheduler (`-DryRun`, `-Days`; log ลง `scheduler/logs`) |
| `scheduler/register_tasks.ps1` | task `ApprovalRetentionDaily` (รายวัน 04:00, `-RetentionTime` ปรับได้) |

หมายเหตุ: คำอธิบายหัวไฟล์ของ `run/retention.ps1` ล้าสมัย (ระบุ `finished_at_utc` และ "ไม่แตะ snapshot") พฤติกรรมจริงคือตามเอกสารนี้ (แตะ snapshot ของคำขอที่จบแล้ว, anchor เป็นเวลาไทย).
exit code ของ `retention_purge.py`: 0 ปกติ, 1 เมื่อ exception หรือ `--days` ต่ำกว่า 30 / `--batch-size` < 1 (`SystemExit` ด้วยข้อความ)

ทดสอบ: ไม่มี test ใน `tests/` ที่ครอบ `retention_purge.py` โดยตรง; ส่วน purge snapshot (header + แถว WIDE + FK) ถูกตรวจใน `sandbox/_verify_wide_flow.py` (ข้อ "purge removed test headers and wide rows")
โดยแทนที่เงื่อนไข lifecycle ให้จำกัดเฉพาะ source ทดสอบ

---

## 7. ตารางเวลา

| งาน | ความถี่ | เวลา | เหตุผล |
|---|---|---|---|
| retention purge | รายวัน | 04:00 | หลัง `ApprovalUnifiedMonthly` (วันที่ 1 03:00) ไม่ชนกับการเขียน `scan_load_log` ของรอบโหลด; ลบวันละน้อยดีกว่าลบรายปีทีเดียว |

---

## 8. Guard

- whitelist ตาราง/คอลัมน์ hard-code (`scan_load_log`, `approval_log`, snapshot) — ไม่ลบตารางอื่น
- strict `<` · batch สั้นๆ commit ทีละก้อน · `RETENTION_DAYS` ขั้นต่ำ 30 · `--dry-run` ก่อนใช้ค่าใหม่

---

## 9. สรุป

- เก็บ 365 วัน (config, floor 30) · anchor `finished_at` / `received_at` / `captured_at` (snapshot ตาม lifecycle)
- ลบ `scan_load_log`, `approval_log`, snapshot ตอนส่งการ์ดของคำขอที่จบแล้ว · ไม่แตะ `approval_status`, ตาราง target, snapshot รายเดือน, config
- batched delete · index ครบทั้งสอง anchor · schedule รายวัน 04:00 · hard delete (archive เป็นทางเลือกอนาคต)
