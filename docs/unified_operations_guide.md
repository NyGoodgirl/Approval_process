# Unified (โซน A) — คู่มือดีไซน์ merge / snapshot / log

> ⚠️ **คอลัมน์ที่กล่าวถึงในคู่มือนี้ (`record_name`, `record_status`, `attributes_json` ฯลฯ) เป็นโครงเดิม 7 คอลัมน์**
> ตอนนี้ `dbo.non_sap_target` / `dbo.sap_target` เป็นแบบ WIDE (คอลัมน์เหมือน `hr`) ส่วนขั้นตอน merge/snapshot/guard/log
> ยังเหมือนเดิม ดูความต่างและวิธีเพิ่ม source ที่ **`docs/wide_layout.md`**

> รวม 20+ source ลง **ตารางเดียว** `dbo.non_sap_target` โดยไม่ให้ข้อมูลข้าม source ปนกัน
> แล้วถ่าย snapshot เก็บภาพรายเดือน ทุกการทำงานบันทึก log ลง `approval.scan_load_log`
>
> เอกสารนี้สรุป "ของจริงที่ build ไว้" (ไม่ใช่แผน) — design เต็มอยู่ใน `design_unified_target.md`
> โค้ด: `src/unified_load.py`, `src/snapshot_unified.py`, `src/cancel_unified.py`, `sql/*.sql`

---

## ภาพรวม

flow หลัก (รายเดือน): **วันที่ xx → scan หา APPROVED → merge ทุก source เข้าตารางเดียว → snapshot**

```
   ส่งการ์ด (send_card)  ── clone_on_send: ถ่ายสำเนา ODS ณ เวลาส่ง ──► approval.approval_snapshot
                            │   (การ์ด/View records อ่านจาก snapshot ไม่ใช่ ODS สด)
                            ▼
   user กด Approve (ทุก source)  →  approval_status.status = APPROVED
                            │   ▲
                            │   └── (ก่อนวันที่ 1: ถ้า owner ไม่กด escalate_to_admin ส่งให้ admin กดแทน)
   วันที่ xx ของเดือน        ▼
   scan_unified(cycle)  ── scan APPROVED (ยังไม่ LOADED) ──┐
                            │                              │ (วนทีละ source ที่ approve)
                            ▼                              ▼
          mark load_status=LOADED          unified_load.merge_one(source, company, cycle, card_version)
          (+ loaded_at)                  │  อ่าน approval.approval_snapshot (ชุดที่อนุมัติ ไม่ใช่ ODS สด)
                                             │  scope source_key ทุก op (กันปน)
                                             ├──► dbo.non_sap_target  (versioned + track delete)
                                             ├──► ops.source_load_status  (freshness ต่อคู่)
                                             └──► approval.scan_load_log   (log ต่อการรัน)
                            │
                            ▼  (merge ครบ + closures)
   snapshot_unified ──►  dbo.NON_SAP_<yyyyMM>  (freeze is_active=1)  ──► scan_load_log (SNAPSHOT)
```

> ⚠️ **สอง snapshot คนละตัว** (อย่าสับสน): `approval_snapshot` = สำเนา ODS **ตอนส่งการ์ด**
> (ชุดที่ผู้อนุมัติเห็น, merge อ่านจากนี่). `NON_SAP_<yyyyMM>` = ภาพ **target หลัง merge** สิ้นเดือน
> (freeze ไว้ตรวจย้อนหลัง). ดูหลักการ snapshot-on-send ที่ §0.5 ด้านล่าง.

`scan_unified.py` คือตัวที่ scheduler เรียกวันที่ 1 — รวม scan→merge→closures→snapshot ในตัวเดียว
(merge/snapshot engine ใช้ `unified_load.py` / `snapshot_unified.py` ที่อธิบายด้านล่าง)

องค์ประกอบ:
| ส่วน | ไฟล์ / object | หน้าที่ |
|---|---|---|
| **snapshot ตอนส่ง** | `src/snapshot_source.py` | clone ODS ณ เวลาส่งการ์ด → approval_snapshot (ชุดที่อนุมัติ) |
| **scan รายเดือน** | `src/scan_unified.py` | วันที่ 1 scan APPROVED → เรียก merge ทุก source → closures → snapshot |
| merge engine | `src/unified_load.py` | โหลดจาก snapshot → non_sap_target (เรียกโดย scan_unified หรือรันมือ) |
| snapshot ตอนส่ง (ตาราง) | `approval.approval_snapshot_header` + `approval.approval_snapshot` | สำเนา ODS ต่อการ์ด |
| snapshot รายเดือน | `src/snapshot_unified.py` | ถ่ายภาพ target สิ้นเดือน |
| cancel | `src/cancel_unified.py` | ยกเลิก batch + compensation |
| ตารางรวม | `dbo.non_sap_target` | เก็บทุก source |
| source (ODS) | `dbo.ods_<SOURCE_KEY>` | ตาราง ODS canonical (merge อ่านตรง ไม่มี view) |
| freshness | `ops.source_load_status` + `ops.v_source_freshness` | สถานะความสด |
| SLA | `ops.v_source_sla_history` | ประวัติโหลดช้า |
| log | `approval.scan_load_log` | audit ทุกการทำงาน |

---

## 0. Scan รายเดือน — `scan_unified.py` (ตัวหลักที่ scheduler เรียก)

วันที่ 1 ของเดือน: scan หา APPROVED ในรอบ แล้ว route ทุก source เข้า `non_sap_target`.

```
scan_unified(cycle):
  1. scan approval_status: status='APPROVED', responded_at < cutoff, ยังไม่ LOADED
  2. จัดกลุ่ม 1 (source_key, company) 1 อัน (เลือก responded ล่าสุด; ที่เหลือ mark SUPERSEDED)
  3. วนแต่ละอัน → unified_load.merge_one(source_key, routing_value, cycle)
       - ผล LOADED              → mark status.load_status='LOADED' + loaded_at
                                  (batch key `cycle:source:company` อยู่ใน non_sap_target.load_batch_key)
       - ผล SKIPPED_EMPTY_SOURCE → mark 'SKIPPED_EMPTY_SOURCE'
       - ผลอื่น (NO_CONFIG/FAILED_*/REJECTED_OLDER_CYCLE) → mark 'FAILED' (any_fail=True)
  4. run_closures(cycle) — ปิดบริษัทที่ถึงรอบปิด
  5. snapshot_unified(cycle) — ถ่ายภาพ (ทำต่อ "เฉพาะเมื่อไม่มี merge/closure ที่ fail")
```

- **source → company**: ดึง `source_key` + `routing_value` จากแถว APPROVED ส่งเข้า `merge_one`
- **idempotent**: rerun รอบเดิม → อันที่ `load_status IN (LOADED, SUPERSEDED)` ถูกข้าม + cycle guard ใน merge_one ซ้อนอีกชั้น
- **ตาราง ODS ขาด canonical/ไม่มีจริง** → clone ตอนส่งการ์ดล้ม (ไม่มี snapshot) → `merge_one` คืน `FAILED_NO_SNAPSHOT` → mark FAILED + log ไม่ crash ทั้งรอบ
- **exit code**: 0 = สำเร็จหมด, 1 = มี merge/closure ที่ fail (scheduler เตือน + ไม่ทำ snapshot รอบนั้น)

```powershell
py src\scan_unified.py --cycle 2027-01            # จริง
py src\scan_unified.py --cycle 2027-01 --dry-run  # ไม่เขียน/ไม่ mark/ไม่ snapshot
py src\scan_unified.py --cycle 2027-01 --no-snapshot
```

> **HR_POSITION ก็ใช้ตัวนี้แล้ว** (ไหลผ่านตาราง `dbo.ods_hr_position` เข้า `non_sap_target` เหมือน source อื่น).
> `scan_load.py` เดิม (HR → `hr_position_target` แยกตาราง) เป็น legacy — ไม่ schedule แล้ว แต่รันมือได้

---

## 0.5 Snapshot ตอนส่งการ์ด — `snapshot_source.py` ★ (ดีไซน์เต็ม: design_approval_snapshot.md)

**ทำไมต้องมี:** ป้องกัน ODS ถูกแก้ระหว่างรออนุมัติ. ถ้าการ์ด/merge อ่าน ODS สด ผู้อนุมัติอาจเห็น
ค่าที่ลูกค้าแก้ไปแล้ว ไม่ใช่ชุดที่ส่งไป. หลักการ: **ถ่ายสำเนา ODS ณ วินาทีกดส่งการ์ด แล้วทุกอย่าง
(การ์ด, View records, การ merge) ยึดสำเนานั้น**.

```
clone_on_send(source_key, company, cycle, request_id, card_version):
  1. ตั้ง SNAPSHOT isolation (ก่อนเริ่ม txn) — point-in-time read กันอ่านซ้ำ/ข้ามแถว
  2. idempotent: มี header ของ scope นี้แล้ว → ALREADY_EXISTS (ส่งซ้ำ = ภาพเดิม)
  3. INSERT header (row_count ชั่วคราว) → INSERT...SELECT rows จาก ODS (statement เดียว)
       - scope = ทั้ง company (ภาพเต็ม — delete detection ต้องเห็นชุดเต็ม)
       - normalize TRIM/CAST ตอน clone (ค่าใน snapshot = ค่าที่ merge จะ hash)
  4. UPDATE header.row_count = จำนวนจริง → commit
     (race 2 เธรด: ตัวที่สองชน UNIQUE → จับเป็น ALREADY_EXISTS ไม่ crash)
```

**เรียกจาก `send_card.py`** ลำดับ: **clone → count/view จาก snapshot → ยิง PA → register PENDING**
(clone ก่อนยิง PA เพื่อให้การ์ดถือยอดจาก snapshot ไม่ใช่ ODS สด)

**header แยก "ว่างจริง" จาก "ไม่มีภาพ":** ODS ว่างตอนส่ง → header row_count=0 → merge SKIPPED;
ไม่เคย clone (การ์ดเก่า) → ไม่มี header → merge FAILED_NO_SNAPSHOT (ไม่ fallback ODS).

**รันมือ (debug):**
```powershell
py src\snapshot_source.py --source-key HR_POSITION --company 1000 --cycle 2027-01 --request-id HR_POSITION:1000 --card-version 1
```

**prerequisite:** DB ต้องเปิด SNAPSHOT isolation (RCSI หรือ ALLOW_SNAPSHOT_ISOLATION).
ตรวจ: `SELECT is_read_committed_snapshot_on, snapshot_isolation_state_desc FROM sys.databases WHERE database_id=DB_ID()`
(datatank_thai เปิดอยู่แล้ว). ถ้าปิด clone จะ fail ชัด — ไม่ถอยไป READ COMMITTED เงียบ ๆ.

---

## 1. Merge — `unified_load.py`

### 1.1 สามโหมด
| โหมด | ฟังก์ชัน / CLI | ใช้เมื่อ |
|---|---|---|
| ต่อคู่ | `merge_one(source, company, cycle)` · `--source-key --company` | กด Approve / รันมือ 1 คู่ |
| ทุกคู่ | `merge_all(cycle)` · `--all` | งานรายเดือน (source แบบ push ไฟล์) |
| ปิดบริษัท | `run_closures(cycle)` · `--closures` | ปิดบริษัทที่ถึงรอบปิด |

### 1.2 flow ภายใน merge_one (ทำใน transaction เดียว) — อ่านจาก snapshot ★ อัปเดต
```
1. อ่าน config       → ตรวจมี source_registry + routing_rule (ไม่มี = NO_CONFIG)
2. ตัดสินจาก header  → ไม่มี header = FAILED_NO_SNAPSHOT ; row_count=0 = SKIPPED_EMPTY_SOURCE ;
                       rows != header.row_count = FAILED_SNAPSHOT_INCOMPLETE
                       (merge อ่านจาก approval_snapshot ของ card_version ที่ APPROVED ไม่ใช่ ODS)
3. applock           → sp_getapplock ต่อ (source, company) กัน merge ชนกัน (transaction-owned)
4. cycle guard       → cycle < last_cycle = REJECTED_OLDER_CYCLE (กันรอบเก่าทับใหม่)
                       + ตั้ง post_snapshot = มี snapshot ของ cycle นี้แล้วหรือยัง
5. DQ check          → NULL / ซ้ำ business_key ใน snapshot = FAILED_DQ
6. delete threshold  → ลบเกินเกณฑ์ = FAILED_DELETE_THRESHOLD (closing ข้ามขั้นนี้)
7. MERGE 3 สเต็ป     → close_changed → insert_new → delete_detect (อ่าน snapshot; scope source+company)
8. freshness         → upsert ops.source_load_status (ไม่ถอย last_cycle_id)
9. log               → insert approval.scan_load_log
10. commit
```
> **เปลี่ยนจากเดิม:** merge เดิมอ่าน `src_view` (ODS) + contract check ตอน merge. ตอนนี้อ่าน
> **snapshot** (ภาพตอนส่งการ์ด) — config/contract ถูกตรวจตั้งแต่ตอน `clone_on_send` (ส่งการ์ด).
> closing run (`is_closing_run=True`) ไม่อ่าน snapshot (ปิดบริษัท = ลบทั้ง scope).
ถ้า error ระหว่างทาง → rollback ทั้งหมด + เขียน log `FAILED_EXCEPTION` + อัปเดต `last_attempt_at`

### 1.3 MERGE 3 สเต็ป (set-based SQL)
| สเต็ป | ทำกับ | ผล |
|---|---|---|
| `_close_changed` | record ที่ `row_hash` เปลี่ยน (หรือเคย DELETED กลับมา) | ปิดเวอร์ชันเก่า `is_active=0, valid_to=now` |
| `_insert_new` | key ใหม่ + ตัวที่เพิ่งปิด | แถวใหม่ `is_active=1, row_state=ACTIVE` |
| `_delete_detect` | record หายจาก source | ไม่ลบจริง → แถวใหม่ `row_state=DELETED` + `deleted_at` |

### 1.4 หัวใจกันปน (no cross-contamination)
ทุก query มี `WHERE source_key = ? AND company_code = ?` เสมอ → merge SOURCE_B ไม่มีทางแตะ SOURCE_C
แม้อยู่ company เดียวกัน. index `UQ_non_sap_active (source_key, company_code, business_key) WHERE is_active=1`
บังคับว่า 1 record มี active ได้แถวเดียว.

### 1.5 row_hash — กัน UPDATE ปลอม
```
row_hash = SHA2_256( record_name ⎸ record_status ⎸ effective_date ⎸ attributes_json )
           (คั่นด้วย NCHAR(31), canonical เท่านั้น, status ค่าดิบ, ไม่ TRIM — view TRIM แล้ว)
```
โหลดซ้ำข้อมูลเดิม → hash ตรง → ไม่ปิด/ไม่ insert → นับเป็น `nochange`. hash นิ่งข้ามรอบ
(deterministic) จึงไม่เกิด UPDATE หลอก ๆ เมื่อข้อมูลไม่เปลี่ยน.

### 1.6 closure (ปิดบริษัท)
`run_closures(cycle)` หาคู่ที่ `routing_rule.closed_from_cycle <= cycle` และยังไม่ `CLOSED`
→ มาร์คทุกแถวในขอบเขตเป็น `DELETED`, result = `CLOSED`, **ข้าม** delete threshold
(เพราะตั้งใจลบยกชุด). รอบปิดที่พลาด (ไม่รัน/ล้ม) ถูกตามเก็บรอบถัดไปเอง.

---

## 2. Freshness & SLA

### 2.1 ops.source_load_status (สถานะล่าสุด 1 แถว/คู่)
merge เขียนทุกครั้ง: `last_cycle_id`, `last_result`, `last_loaded_at`, `last_attempt_at`,
`source_as_of` (ข้อมูลสด ณ เวลาไหนฝั่ง source), `active_rows`.
กฎ: **ไม่ถอย last_cycle_id** ยกเว้น cancel (recompute).
`REJECTED_OLDER_CYCLE` และ `CANCELLED` ไม่แตะตารางนี้ (เขียนแค่ log) เพื่อไม่ให้ freshness เพี้ยน.

### 2.2 ops.v_source_freshness — flag
| flag | เงื่อนไข |
|---|---|
| `NEVER_LOADED` | ไม่เคยโหลด (ไม่มีแถวใน status) |
| `CLOSED` | บริษัทปิดแล้ว (last_result = CLOSED) |
| `FAILING` | last_result ไม่ใช่ LOADED/SKIPPED_EMPTY_SOURCE/CLOSED |
| `STALE` | ข้อมูลเก่ากว่า `expected_refresh_days + grace_days` (ตั้งใน source_registry) |
| `OK` | โหลดสำเร็จและยังสด |

### 2.3 ops.v_source_sla_history — รายรอบจาก log
`days_over_sla = DATEDIFF(วันแรกของ cycle → finished_at) − expected_refresh_days`
ค่าบวก = โหลดช้ากว่ากำหนด, ค่าลบ = ทันเวลา.

---

## 3. Snapshot — `snapshot_unified.py`

ถ่ายภาพ `non_sap_target` เฉพาะ `is_active=1` ลงตารางแยก `NON_SAP_<yyyyMM>` = freeze "สิ้นเดือนนั้นเป็นยังไง".

### 3.1 สี่เฟส (atomic ด้วย swap)
```
1. guard ความครบ  → ทุกคู่ใน routing_rule (active, NON_SAP) ต้องโหลดครบ cycle นั้น
                     ไม่ครบ = BLOCKED (exit 2) บอกว่าขาดคู่ไหน (กลุ่ม A/B/C)
2. CREATE __tmp    → copy is_active=1 ภายใต้ SET TRANSACTION ISOLATION LEVEL SNAPSHOT (ไม่ block merge)
3. ADD PK          → (source_key, company_code, business_key)
4. sp_rename swap  → สลับ __tmp เป็นตารางจริง (atomic) + log
```

### 3.2 guard แยก 3 กลุ่ม (เมื่อ BLOCKED)
- **A** = ไม่มีผล scan เลย (ตามคนส่งไฟล์/อนุมัติ)
- **B** = โหลดล้ม (FAILED_*) / NO_CONFIG (แก้ config แล้ว merge)
- **C** = เคย LOADED แต่รอบนี้ source ว่าง → ยืนยันบริษัทปิดด้วย `--force`

คู่ที่ปิดสำเร็จแล้ว (`closed_from_cycle < cycle` และ `last_result=CLOSED`) ไม่นับว่าต้องมา.
`CLOSED` ในรอบปิด ถือว่า "ครบ" (มี DELETED แล้ว).

### 3.3 exit code
| code | ความหมาย | ทำอะไรต่อ |
|---|---|---|
| 0 | SNAPSHOT / SNAPSHOT_SKIPPED (มีอยู่แล้ว) | ไม่ต้องทำอะไร |
| 2 | SNAPSHOT_BLOCKED — ข้อมูลไม่ครบ | ตามงานให้ครบ แล้วรัน `--force` เมื่อยืนยัน |
| 1 | SNAPSHOT_FAILED — error ระบบ | สืบปัญหา |

### 3.4 post_snapshot
ถ้า snapshot ของ cycle ถูกถ่ายไปแล้ว แล้วมี approve/merge มาทีหลัง → แถว log ของ merge นั้น
ติด `post_snapshot = 1` (รู้ว่า approve ช้ากว่าภาพสิ้นเดือน — อาจต้อง snapshot ซ้ำด้วย `--overwrite`).

---

## 4. ตาราง `dbo.non_sap_target` — ทุกคอลัมน์

**row_sk** = surrogate key; 1 แถว = 1 เวอร์ชัน (record เดียวมีได้หลายแถวตามประวัติ)

| กลุ่ม | คอลัมน์ | ชนิด | ความหมาย |
|---|---|---|---|
| **key** | `source_key` | NVARCHAR(128) CS_AS | มาจาก source ไหน — **ตัวกันปน** scope ทุก op |
| | `company_code` | NVARCHAR(64) CS_AS | บริษัท/หน่วย (routing_value) |
| | `business_key` | NVARCHAR(128) CS_AS | รหัส record จริงฝั่ง source |
| **data** | `record_name` | NVARCHAR(256) | ชื่อ/คำอธิบายหลัก |
| | `record_status` | NVARCHAR(64) | สถานะ **ค่าดิบ** (ยังไม่ map) |
| | `effective_date` | DATE | วันที่มีผล |
| | `attributes_json` | NVARCHAR(MAX) | field พิเศษต่อ source เป็น JSON (ABSENT ON NULL = NULL ไม่เป็น key) |
| **version** | `row_hash` | VARBINARY(32) | SHA2_256 canonical — ตรวจ "เปลี่ยนไหม" |
| | `valid_from` | DATETIME2(3) | เวอร์ชันเริ่มเมื่อไหร่ |
| | `valid_to` | DATETIME2(3) | เวอร์ชันปิดเมื่อไหร่ (active = NULL) |
| | `is_active` | BIT | 1 = เวอร์ชันปัจจุบัน |
| | `row_state` | NVARCHAR(16) | ACTIVE / DELETED (tombstone) / CANCELLED |
| **lineage** | `source_system` | NVARCHAR(16) | default NON_SAP |
| | `cycle_id` | CHAR(7) | รอบ YYYY-MM |
| | `request_id` | NVARCHAR(128) CS_AS | รหัสคำขอ/การเรียก merge |
| | `load_batch_key` | NVARCHAR(256) CS_AS | `cycle:source:company` — cancel ใช้จับ batch |
| | `loaded_at` | DATETIME2(3) | เวลาที่โหลดแถวนี้ |
| | `source_as_of` | DATETIME2(3) | ข้อมูล source สด ณ เวลาไหน (คำนวณ STALE) |
| | `deleted_at` | DATETIME2(3) | เวลาถูกมาร์ค DELETED |
| **cancel** | `cancel_event_id` | NVARCHAR(128) | id event ยกเลิก |
| | `cancelled_at` | DATETIME2(3) | เวลายกเลิก |
| | `cancel_reason` | NVARCHAR(2000) | เหตุผลยกเลิก |

ตัวอย่าง (DEMO cycle 2050-01, เพิ่งโหลดครั้งแรก → ทุกแถว active/ACTIVE):
```
DEMO_B | D1000 | DV1 | Acme Co  | Active | {"region":"APAC"}   ← vendor มี region
DEMO_B | D1000 | DV2 | Beta Ltd | Active | {}                   ← region NULL → JSON ว่าง
DEMO_C | D2000 | DCC2| HR Dept  | Open   | {"budget_tier":"2"}  ← owner_email NULL → เหลือ tier
```

---

## 5. ตาราง log — `approval.scan_load_log`

merge / closure / snapshot เขียนลงตารางเดียวกัน 1 แถว/การทำงาน.

| คอลัมน์ | ความหมาย |
|---|---|
| `log_id` | PK รันเลข |
| `cycle_id` | รอบ |
| `source_key` / `company_code` | คู่ที่ทำ (snapshot เป็น NULL) |
| `result` | LOADED / SKIPPED_EMPTY_SOURCE / NO_CONFIG / REJECTED_OLDER_CYCLE / FAILED_DQ / FAILED_* / CLOSED / SNAPSHOT* |
| `inserted/updated/deleted/nochange_count` | เปลี่ยนกี่แถว |
| `post_snapshot` | merge นี้เกิดหลัง snapshot แล้วไหม |
| `source_as_of` | ข้อมูล source สด ณ เวลาไหน |
| `error_message` | ข้อความ error / FORCED / blocked=... |
| `started_at` / `finished_at` | เวลาเริ่ม/เสร็จ |

---

## 6. วิธีดู log

### 6.1 ผ่านสคริปต์ (แนะนำ — จัดรูปให้อ่านง่าย)
```powershell
.\run\show-log.ps1                 # ดูทั้งหมด (filter DEMO_ เป็น default)
.\run\show-log.ps1 -Filter HR_POSITION
.\run\show-log.ps1 -Filter SOURCE_   # prefix match
```
โชว์ 4 ส่วน: log merge/closure · log snapshot · SLA history · freshness flag ปัจจุบัน
(ผลเขียนลง `_show_log_out.txt` ด้วย)

### 6.2 ผ่าน SQL ตรง (DBeaver)
```sql
-- log การ merge / closure (ไม่เอา snapshot)
SELECT log_id, cycle_id, source_key, company_code, result,
       inserted_count, updated_count, deleted_count, nochange_count,
       post_snapshot, source_as_of, finished_at
FROM approval.scan_load_log
WHERE result NOT LIKE 'SNAPSHOT%'
ORDER BY log_id DESC;

-- log การ snapshot
SELECT log_id, cycle_id, result, active_before AS target_active,
       inserted_count AS snap_rows, error_message, finished_at
FROM approval.scan_load_log
WHERE result LIKE 'SNAPSHOT%'
ORDER BY log_id DESC;

-- สถานะความสด (flag) ปัจจุบัน
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag, source_key, company_code;

-- ประวัติ SLA ว่ารอบไหนช้า (บวก = ช้ากว่ากำหนด)
SELECT * FROM ops.v_source_sla_history WHERE days_over_sla > 0 ORDER BY days_over_sla DESC;

-- ดูข้อมูลในตารางรวม (รวมแถว DELETED/CANCELLED)
SELECT source_key, company_code, business_key, record_name, record_status,
       is_active, row_state, cycle_id, attributes_json
FROM dbo.non_sap_target
WHERE source_key = 'HR_POSITION'          -- เปลี่ยนตามต้องการ
ORDER BY company_code, business_key, row_sk;

-- ดู snapshot เดือนหนึ่ง
SELECT * FROM dbo.NON_SAP_205001;
```

### 6.3 ผ่าน log ไฟล์ของ scheduler (เมื่อรันอัตโนมัติ)
```
scheduler\logs\unified_merge_<cycle>_<timestamp>.log
scheduler\logs\unified_closures_<cycle>_<timestamp>.log
scheduler\logs\unified_snapshot_<cycle>_<timestamp>.log
```

---

## 7. รันเอง (ไม่ผ่าน scheduler)

```powershell
# flow หลัก: scan APPROVED → merge ทุก source → closures → snapshot (เหมือนที่ scheduler ทำวันที่ 1)
py src\scan_unified.py --cycle 2027-01

# --- หรือเรียก engine ตรง ๆ (debug / รันเฉพาะส่วน) ---
# merge 1 คู่
py src\unified_load.py --source-key SOURCE_B --company 1000 --cycle 2027-01
# merge ทุกคู่ active ของ cycle
py src\unified_load.py --all --cycle 2027-01
# ปิดบริษัทที่ถึงรอบปิด
py src\unified_load.py --closures --cycle 2027-01
# snapshot
py src\snapshot_unified.py --cycle 2027-01            # skip ถ้ามี
py src\snapshot_unified.py --cycle 2027-01 --overwrite
py src\snapshot_unified.py --cycle 2027-01 --force    # ข้าม guard (ยืนยันโดยคน)
# cancel batch ล่าสุด
py src\cancel_unified.py --source-key SOURCE_B --company 1000 --cycle 2027-01 `
   --cancelled-by me@x --reason "ส่งผิดรอบ"
```
หรือใช้ shortcut: `.\run\unified.ps1 -All -Cycle 2027-01`

งานรายเดือนอัตโนมัติ (scan APPROVED → merge → closures → snapshot) อยู่ที่
`scheduler\run_monthly_unified.ps1` ซึ่งเรียก `scan_unified.py` (ดู `scheduler\README.md`).
