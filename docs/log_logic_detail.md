# Log ละเอียด — ลอจิก, ความต่าง, และทุกคอลัมน์

เอกสารนี้เจาะลึก **3 log หลัก** ในระบบ: ลอจิกการเขียนต่างกันยังไง และ **แต่ละคอลัมน์
ทำอะไร / ใครเป็นคนเขียน / เขียนตอนไหน**

เน้นที่ "ทำไมค่านี้ถึงอยู่ตรงนี้" ไม่ใช่แค่ชนิดข้อมูล (ชนิด/constraint ดูที่
`docs/schema_reference.md`; ภาพรวม flow ดูที่ `docs/log_flow.md`)

> ที่มา (schema จริง): `sql/schema.sql` (approval_status, approval_log),
> `sql/target_hr_position.sql` (scan_load_log)
> ที่มา (ลอจิก): `src/approval_store.py`, `src/audit_store.py`, `src/callback_app.py`,
> `src/scan_unified.py`, `src/unified_load.py`, `src/expire_and_resend.py`

---

## 0. ความต่างแบบ 1 บรรทัด

| log | โมเดล | ตอบคำถาม | จำนวนแถว |
|---|---|---|---|
| `approval_status` | **current-state** (ทับของเก่า) | "ตอนนี้การ์ดนี้สถานะอะไร" | 1 แถว/การ์ด คงที่ |
| `approval_log` | **event log** (append, idempotent) | "ใครกด approve/reject เมื่อไหร่ กี่ครั้ง" | โตตามจำนวน callback |
| `scan_load_log` | **activity log** (append) | "แต่ละรอบ merge อะไรเข้า target บ้าง" | โตเร็วสุด (ทุก merge/closure/snapshot) |

**แก่นความต่าง:**
- `approval_status` เป็น **state machine** — เขียนแบบ `UPDATE` ทับ จึงเก็บได้แค่ "ปัจจุบัน"
  การเขียนสำคัญ ๆ เป็น **conditional UPDATE** (เขียนได้เฉพาะถ้าเงื่อนไขปัจจุบันตรง) + เช็ค
  `@@ROWCOUNT` กัน race
- `approval_log` เป็น **audit ที่กันซ้ำ** — `event_id` เป็นกุญแจ idempotency ยิง event เดิมซ้ำ
  ไม่ประมวลซ้ำ มี lifecycle ย่อย (PROCESSING → COMPLETED/FAILED)
- `scan_load_log` เป็น **บันทึกกิจกรรม** — `INSERT` อย่างเดียว ไม่เคยอัปเดต/ลบ (append-only แท้)
  1 แถว = 1 ครั้งที่แตะ target

---

# 1. `approval.approval_status` — state machine ของการ์ด

**PK** `(cycle_id, request_id)` · **1 แถว = 1 การ์ด** · ทับของเก่า

## ลอจิกการเขียน (ใครแตะตอนไหน)

| ตอน | โดย | ทำอะไรกับแถว |
|---|---|---|
| ส่งการ์ดครั้งแรก | `register_send` (send_card) | **INSERT** แถวใหม่ status=PENDING, card_version=1, resend_count=0, `waiting`=ผู้รับการ์ด, `action`=SENT |
| resend (หมดอายุ/escalate/resubmit/manual) | `register_send` / `resubmit` / `bump_for_manual_resend` | **UPDATE ทับ**: status=PENDING, card_version+1, resend_count+1, ล้าง responded/load, `waiting`=ผู้รับการ์ดใบใหม่ (admin ถ้า escalate), `action`=RESEND; escalate คง `escalated_at`, resend ปกติล้างเป็น NULL |
| กด Approve/Reject | `mark_decision` (callback) | **conditional UPDATE**: `WHERE status=PENDING AND card_version ตรง` → เช็ค rowcount; ผ่าน=APPLIED (`waiting`=NULL, `action`=RESPONDED), ไม่ผ่าน=STALE_CARD/NOT_PENDING |
| หมดอายุ | `mark_expired` (expire job) | **conditional UPDATE** → EXPIRED (`waiting`=NULL, `action`=EXPIRED) `WHERE status=PENDING AND card_version ตรง` |
| escalate | `mark_escalated` (escalate job) | **conditional UPDATE** ประทับ `escalated_at` `WHERE status=PENDING AND card_version ตรง AND escalated_at IS NULL` (atomic กันซ้ำ) |
| โหลดเข้า target | `_set_load_status` (scan_unified) | **UPDATE** load_status=LOADED/SUPERSEDED/FAILED + loaded_at |

**หัวใจ: ทำไมต้อง conditional UPDATE + เช็ค rowcount**
callback (approve) กับ expire อาจรันพร้อมกัน ถ้าเขียนทับตรง ๆ จะแย่งกัน วิธีกันคือ UPDATE
ที่มีเงื่อนไข `status=PENDING AND card_version=?` แล้วดู `@@ROWCOUNT`: ถ้า 0 = มีคนเปลี่ยนไปก่อน
(หรือเป็นการ์ดเวอร์ชันเก่า/stale) → ไม่ทับของเขา ใครเขียนสำเร็จคนแรกชนะ

## แต่ละคอลัมน์ทำอะไร

| คอลัมน์ | ใครเขียน | ความหมาย / ทำไมมี |
|---|---|---|
| `cycle_id` | send (PK) | รอบ YYYY-MM — scan โหลด cycle = เดือนที่รัน |
| `request_id` | send (PK) | 1 คำขอ/การ์ด |
| `source_system` | send | NON_SAP / SAP |
| `status` | send/callback/expire | **สถานะปัจจุบัน** PENDING/APPROVED/REJECTED/EXPIRED |
| `card_version` | send/resend | เวอร์ชันการ์ด resend=+1 → ใบเก่าเป็น STALE (callback เช็กเวอร์ชันตรงถึงกดได้) |
| `event_id` | send | id ของ event ส่งการ์ด (ผูกการ์ดที่ส่งกับ callback) |
| `notified_at` | send | ส่งการ์ดเมื่อไหร่ |
| `expires_at` | send (now+expiry_hours) | การ์ดหมดอายุเมื่อไหร่ — expire job หา PENDING ที่ `now>=นี่` |
| `responded_at` | callback | **ผู้ใช้กดเมื่อไหร่** — scan ใช้เป็น cutoff (กดก่อน cutoff ถึงโหลด) |
| `responded_by` | callback | ใครกดจริง (อีเมล) — ไม่ใช่ "รอใคร" (ดู `waiting`) |
| `record_count` | send | จำนวน record ที่การ์ดครอบ (จาก snapshot) |
| `target_table` | send | ตารางปลายทาง |
| `source_key` | send | **source** — scan ส่งเข้า merge (scope) |
| `routing_value` | send | **company** — scan ส่งเข้า merge (scope) |
| `source_table` | send | ตาราง source |
| `resend_count` | resend (+1) | resend ไปกี่ครั้ง — ค่าสูง = การ์ดค้างนาน (ช่วยดู lapse) |
| `escalated_at` | escalate | ถูก escalate ให้ admin เมื่อไหร่ (NULL=ยัง) — กัน escalate ซ้ำ |
| `responder_role` | callback | OWNER/ADMIN — ใครกดจริง (NULL=ยังไม่มีใครกด) |
| `load_status` | scan | LOADED/FAILED/SKIPPED_EMPTY_SOURCE/SUPERSEDED — กัน scan ซ้ำ + แยก case |
| `loaded_at` | scan | โหลดเข้า target เมื่อไหร่ |
| `updated_at` | ทุก UPDATE (default เวลาไทย ICT) | แก้ล่าสุดเมื่อไหร่ |
| `waiting` | send/resend/escalate (ล้างตอน callback/expire) | **การ์ด PENDING รอใครกด** — UPN ที่การ์ดใบล่าสุดส่งไปหา, NULL เมื่อจบแล้ว |
| `action` | ทุก transition | เหตุการณ์ล่าสุด SENT/RESEND/EXPIRED/RESPONDED (escalate = RESEND) |

> คอลัมน์ที่ถอดแล้ว: `comment`, `approval_type`, `load_batch_key` (ดู `sql/migrate_drop_comment_apptype_batchkey.sql`)

---

# 2. `approval.approval_log` — audit + idempotency ของ callback

**PK** `event_id` · **1 แถว = 1 callback (1 ครั้งที่ PA ยิงผลกลับ)** · append

## ลอจิกการเขียน — lifecycle ย่อยของ 1 event

ต่างจากอีก 2 log: แถวนี้ **INSERT ครั้งเดียว แล้ว UPDATE สถานะย่อยในตัวมันเอง** (ไม่ใช่ append
หลายแถวต่อ event) ผ่าน 3 เมธอดใน `audit_store.py`:

```
claim(event)      -- ก้าวแรกของทุก callback
  ├─ ไม่เคยมี event_id  -> INSERT processing_status=PROCESSING, retry_count=0  -> return True
  ├─ มีแล้ว + ข้อมูลตรง + status=FAILED -> UPDATE เป็น PROCESSING, retry_count+1 -> True (retry ได้)
  ├─ มีแล้ว + status=PROCESSING/COMPLETED       -> return False (= DUPLICATE_IGNORED, ไม่ทำซ้ำ)
  └─ มีแล้ว + request/decision/responder ต่าง   -> raise (event_id collision)

complete(event)   -- หลังประทับ status สำเร็จ
  └─ UPDATE processing_status=COMPLETED, processed_at=now, ล้าง error

fail(event, type, msg)  -- ถ้าประมวลผลพัง
  └─ UPDATE processing_status=FAILED, processed_at=now, error_type/message
```

**ลำดับใน callback (`callback_app.py`):** auth → validate → resolve role → **claim** →
mark_decision (status) → **complete** (หรือ **fail**). claim มาก่อน stamp เสมอ เพื่อจองสิทธิ์
ประมวลผล event นี้ ถ้า stamp ไม่ผ่าน (การ์ด stale/หมดอายุ) ก็ `complete` ปิด event กันค้าง

**idempotency อยู่ที่นี่ ไม่ใช่ที่ status** — PA ยิงซ้ำ (network retry) event เดิม → claim คืน
False → ตอบ `DUPLICATE_IGNORED` ไม่ประทับ status ซ้ำ

## แต่ละคอลัมน์ทำอะไร

| คอลัมน์ | ใครเขียน | ความหมาย / ทำไมมี |
|---|---|---|
| `event_id` | claim (PK) | id ของ callback — **กุญแจ idempotency** ยิงซ้ำ id เดิม = ไม่ทำซ้ำ |
| `request_id` | claim | trace กลับหา status แถวไหน |
| `cycle_id` | claim | trace + แยกรอบ |
| `card_version` | claim | เวอร์ชันการ์ดที่ event นี้อ้างถึง — ผูก event กับใบที่ถูกกด (stale-card) |
| `decision` | claim | APPROVE / REJECT |
| `responded_by` | claim | ใครกด (อีเมล จาก payload) |
| `responded_at` | claim | **เวลาที่ผู้ใช้กด** (จาก callback payload) |
| `received_at` | claim (default เวลาไทย ICT) | **เวลา endpoint รับ callback** (ต่างจาก responded ถ้า PA หน่วง) |
| `source_key` / `routing_value` | claim | context ของการ์ด |
| `processing_status` | claim/complete/fail | **lifecycle ย่อย**: PROCESSING→COMPLETED/FAILED |
| `processed_at` | complete/fail | ประมวลผลเสร็จ/ล้มเมื่อไหร่ |
| `error_type` | fail | ชื่อ exception class ที่ทำให้ประมวลผล callback ล้ม เช่น `ProgrammingError` (sanitize แล้ว ตัด 200 ตัว; ไม่เก็บข้อความ error) |
| `retry_count` | claim (+1 ตอน retry) | event นี้ถูก retry กี่ครั้ง (FAILED → PROCESSING) |
| `responder_role` | claim | **OWNER/ADMIN** — event นี้กดในฐานะอะไร (callback resolve จาก routing_rule) |
| `acted_on_behalf_of` | claim | ถ้า ADMIN กดแทน = **UPN ของ owner** ที่ถูกกดแทน (NULL ถ้า owner กดเอง) |

**ตอบ "ใครทำอะไรตอนไหน" ได้ครบจาก log นี้:** ใคร=`responded_by`+`responder_role`
(+`acted_on_behalf_of` ถ้ากดแทน), ทำอะไร=`decision`, ตอนไหน=`responded_at` (กด) +
`received_at` (ระบบรับ) + `processed_at` (ประมวลเสร็จ)

---

# 3. `approval.scan_load_log` — activity log ของการ merge

**PK** `log_id` (IDENTITY) · **1 แถว = 1 ครั้งที่แตะ target** (merge 1 คู่ / closure / snapshot) · append แท้

## ลอจิกการเขียน

append-only ล้วน ไม่มี UPDATE/DELETE ทุกครั้งที่ `merge_one` / `run_closures` / `snapshot`
ทำงานเสร็จ จะ **INSERT 1 แถวใหม่** บันทึกว่าทำอะไรไปกี่แถว:
- `scan_unified` รัน 1 รอบ → 1 `run_id` → หลายแถว (1 ต่อ source·company ที่ merge)
- closure → แถว `result=CLOSED`
- snapshot → แถว `result=SNAPSHOT*` (company_code=NULL เพราะเป็นระดับ cycle)

ต่างจากอีก 2 log ชัดเจน: **ไม่มี state ให้ทับ** — เป็นประวัติดิบว่า "รอบนี้เกิดอะไร" ใช้สืบ
ย้อนหลังและทำ SLA/freshness

## แต่ละคอลัมน์ทำอะไร

| คอลัมน์ | ความหมาย / ทำไมมี |
|---|---|
| `log_id` | PK รันเลขอัตโนมัติ (IDENTITY) |
| `run_id` | uuid ต่อ 1 รอบ scan — group ทุก source ในรอบเดียวกัน |
| `cycle_id` | รอบที่ทำ |
| `request_id` | คำขอที่ trigger merge นี้ |
| `company_code` | company ที่ merge (snapshot = NULL เพราะเป็นระดับ cycle) |
| `result` | **ผลลัพธ์**: LOADED / SKIPPED_EMPTY_SOURCE / CLOSED / REJECTED_OLDER_CYCLE / FAILED_DQ / FAILED_* / SNAPSHOT* / NO_CONFIG |
| `source_count` | source มีกี่แถว (company นี้) |
| `active_before` | active ใน target ก่อนโหลด (เทียบ delete threshold) |
| `inserted_count` | insert กี่แถว (เวอร์ชันใหม่) |
| `updated_count` | update กี่แถว (row_hash เปลี่ยน → ปิดเก่า+insert ใหม่) |
| `deleted_count` | มาร์ค DELETED กี่แถว (หายจาก source) |
| `nochange_count` | ไม่เปลี่ยนกี่แถว (hash ตรง → ข้าม, idempotent) |
| `dry_run` | เป็นการลอง (ไม่เขียน target จริง) |
| `error_message` | error / FORCED / blocked=... (free text) |
| `started_at` | เริ่ม merge เมื่อไหร่ |
| `finished_at` | เสร็จเมื่อไหร่ (default เวลาไทย ICT) — ใช้คำนวณ SLA |

> หมายเหตุ: schema_reference อ้างถึงคอลัมน์ `post_snapshot` / `source_as_of` ในบางที่ —
> ตาม `sql/target_hr_position.sql` ตารางพื้นฐานไม่มี 2 คอลัมน์นี้ (อาจเพิ่มด้วย migration แยก
> ถ้ามี). คอลัมน์ที่ยืนยันจาก CREATE TABLE คือรายการด้านบน

---

# 4. สรุปความต่าง — เลือกดู log ไหนเมื่ออยากรู้อะไร

| อยากรู้ | ดูที่ | คอลัมน์หลัก |
|---|---|---|
| ตอนนี้การ์ดสถานะอะไร / โหลดเข้า target ยัง | `approval_status` | `status`, `action`, `load_status`, `card_version` |
| การ์ด PENDING รอใครกดอยู่ | `approval_status` | `waiting` (`WHERE status='PENDING'`) |
| ใครกด approve/reject เมื่อไหร่ กดแทนใคร | `approval_log` | `responded_by`, `responder_role`, `acted_on_behalf_of`, `decision`, `responded_at` |
| callback ถูกประมวลสำเร็จไหม / retry กี่ครั้ง | `approval_log` | `processing_status`, `retry_count`, `error_type` |
| รอบ merge นี้เปลี่ยน target กี่แถว | `scan_load_log` | `result`, `inserted/updated/deleted/nochange_count` |
| source ไหนโหลดช้า (รายรอบ) | `scan_load_log` | `result`, `finished_at` |
| source ไหน **merge ล่าสุดล้ม** (FAILED) | `ops.v_source_freshness` | `freshness_flag=FAILING` (+ ดูสาเหตุที่ `scan_load_log.result`) |
| source ไหนปัจจุบันสด/เก่า/ปิด | `ops.v_source_freshness` | `freshness_flag` = OK/STALE/CLOSED/NEVER_LOADED |
| source ไหนไม่ถูกตัดสินใจทั้งรอบ (lapse) | `approval_status` | `status=EXPIRED` ค้าง + `resend_count` สูง |

> freshness จับ FAILED_* (ข้อมูลผิด: DQ/delete-threshold/snapshot) เป็น `FAILING` แล้ว — merge
> ที่ล้มจึงเห็นได้จาก flag โดยตรง ไม่ต้องไล่ `scan_load_log` เอง (ใช้ log ดูสาเหตุเชิงลึกเท่านั้น).
> ส่วน REJECTED_OLDER_CYCLE/CANCELLED ไม่ทำให้ FAILING (ข้อมูลใน target ยังถูก)

**ประวัติเต็มของ 1 request (รวม 3 log):**
```
py run/_show_request.py <request_id> [cycle_id]
```

---

# 5. Snapshot ตอนส่งการ์ด — ทำไมแยก 2 ตาราง (`approval_snapshot_header` + `approval_snapshot`)

ตอนส่งการ์ด ระบบถ่าย "ภาพ" ของข้อมูล ODS ณ เวลานั้นเก็บไว้ เพื่อให้ **ผู้อนุมัติเห็นชุดไหน
merge โหลดชุดนั้นเป๊ะ** (ODS แก้หลังส่งไม่กระทบ). ภาพนี้เก็บใน **2 ตารางคู่กัน** แบบ
header–detail (เหมือนใบปะหน้ากล่อง + ของในกล่อง)

## 5.1 สองตารางนี้คืออะไร

| ตาราง | เปรียบเหมือน | 1 แถว = | เก็บอะไร |
|---|---|---|---|
| `approval_snapshot_header` | **ใบปะหน้า** | 1 การ์ด (1 scope) | สรุป: ถ่ายภาพแล้ว + ได้กี่แถว + เมื่อไหร่ (ไม่เก็บตัวข้อมูล) |
| `approval_snapshot` | **ของในกล่อง** | 1 record | ตัวข้อมูลจริง 7 canonical (business_key, record_name, ...) |

**ตัวอย่าง:** ส่งการ์ดบริษัท 1000 ที่มีพนักงาน 3 คน →
- `approval_snapshot_header`: ได้ **1 แถว** (`row_count=3`, `captured_at=10:00`)
- `approval_snapshot`: ได้ **3 แถว** (EMP001/EMP002/EMP003) ทุกแถวชี้กลับ header ด้วย `snapshot_header_id`

## 5.2 header เก็บอะไร (1 แถว/การ์ด)

header **ไม่เก็บข้อมูลพนักงาน** เก็บแค่ข้อมูลสรุปของการถ่ายภาพ 1 ครั้ง:

| คอลัมน์ | ความหมาย | ตัวอย่าง |
|---|---|---|
| `snapshot_header_id` | PK | 5 |
| `cycle_id` | รอบ | 2026-11 |
| `source_key` / `company_code` | source + บริษัท | HR_POSITION / 1000 |
| `card_version` | เวอร์ชันการ์ด | 1 |
| `request_id` | คำขอ | HR_POSITION:1000 |
| `row_count` | **ถ่ายได้กี่แถว** (0 = ว่างจริง) | 3 |
| `captured_at` | ถ่ายเมื่อไหร่ | 2026-11-02 10:00 |

อ่านเป็นประโยค: "การ์ดบริษัท 1000 รอบ 2026-11 เวอร์ชัน 1 ถ่ายภาพตอน 10:00 ได้ 3 แถว"

## 5.3 ทำไมต้องมี header — มีแค่ snapshot ตารางเดียวไม่ได้หรือ

ได้ในทางเทคนิค **ถ้าทุกบริษัทมีข้อมูลเสมอ** แต่จะพังเคสเดียว: **บริษัทที่ไม่มีข้อมูลเลยในรอบนั้น**

ถ้ามีแค่ `approval_snapshot` ตารางเดียว แล้วบริษัทหนึ่งถ่ายภาพได้ 0 แถว → ในตารางจะ
**ไม่มีแถวของบริษัทนั้นเลย** ทำให้ตอน merge ถามว่า "ถ่ายภาพหรือยัง?" แล้ว **แยกไม่ออก**
ระหว่าง 2 กรณีที่ความหมายตรงข้ามกัน:

| กรณี | ควรทำ | ถ้ามีแค่ตารางเดียว |
|---|---|---|
| ถ่ายแล้วแต่ **ว่างจริง** (บริษัท 0 คน) | ข้ามไปเฉย ๆ (`SKIPPED_EMPTY_SOURCE`) | เห็นเป็น "ไม่มีแถว" |
| **ยังไม่ได้ถ่าย** (ลืม/การ์ดเก่า) | error เตือน (`FAILED_NO_SNAPSHOT`) | เห็นเป็น "ไม่มีแถว" |

ทั้งคู่ = "ไม่มีแถว" เหมือนกันเป๊ะ → ระบบตัดสินผิดได้ (เงียบข้ามทั้งที่ลืมถ่าย = ข้อมูลหาย
เงียบ / หรือเตือนลวงทั้งที่ว่างปกติ)

**header แก้ตรงนี้:**
- ถ่ายแล้ว (แม้ว่าง) → **มี header** (`row_count=0`) → รู้ว่า "ถ่ายแล้ว ว่างจริง"
- ไม่เคยถ่าย → **ไม่มี header เลย** → รู้ว่า "ยังไม่ถ่าย = ผิดพลาด"

## 5.4 ประโยชน์อื่นของ header (นอกจากแยกว่าง/ไม่มีภาพ)

1. **กัน clone ซ้ำที่ชั้น DB** — `UQ_snaph_scope UNIQUE (cycle, source, company, card_version)`
   อยู่ที่ header. ส่งการ์ดซ้ำ/retry → ชน UNIQUE → no-op ได้ภาพเดิม ไม่ซ้ำ
2. **ตรวจภาพครบไหม** — merge เทียบ "จำนวน rows จริง == `header.row_count`" ถ้าไม่ตรง =
   `FAILED_SNAPSHOT_INCOMPLETE` (ภาพค้าง/เพี้ยน). ต้องมี row_count ที่ header เป็นตัวอ้างอิง

## 5.5 สรุป

- **header = "ใบยืนยันว่าการ์ดนี้ถ่ายภาพแล้ว และควรมีกี่แถว"** (1 แถว/การ์ด)
- **snapshot = "เนื้อข้อมูลในภาพ"** (หลายแถว = record จริงแต่ละตัว)
- เหตุผลหลักที่แยก: ให้ระบบแยก **"ว่างจริง" ออกจาก "ยังไม่ถ่าย"** ได้ (ถ้ารวมตารางเดียว
  2 เคสนี้หน้าตาเหมือนกัน → ตัดสินผิดได้) · เสริมด้วยกัน clone ซ้ำ + ตรวจภาพครบ

> ดีไซน์เต็ม: `docs/design_approval_snapshot.md` · คอลัมน์ครบ: `docs/schema_reference.md` ข้อ 13/14
