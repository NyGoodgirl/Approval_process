# Log ละเอียด — ลอจิก, ความต่าง, และทุกคอลัมน์

เอกสารนี้เจาะลึก log/ตารางสถานะของระบบ: ลอจิกการเขียนต่างกันอย่างไร และแต่ละคอลัมน์ใครเขียน เขียนตอนไหน
ภาพรวม flow ดูที่ `docs/log_flow.md` โครงสร้างตารางอื่นๆ ดูที่ `docs/schema_reference.md`

> ที่มา (schema): `sql/schema.sql` (`approval_status`, `approval_log`), `sql/migrate_*.sql` (คอลัมน์/constraint ที่เพิ่มภายหลัง),
> `sql/target_hr_position.sql` + `sql/migrate_scan_load_log_*.sql` (`scan_load_log`), `sql/ops_freshness.sql` (`ops.*`),
> `sql/migrate_routing_rule_history.sql`, `sql/approval_snapshot.sql`
> ที่มา (ลอจิก): `src/approval_store.py`, `src/audit_store.py`, `src/callback_app.py`, `src/send_card.py`,
> `src/expire_and_resend.py`, `src/resubmit_card.py`, `src/escalate_to_admin.py` (legacy), `src/scan_unified.py`, `src/unified_load.py`,
> `src/snapshot_unified.py`, `src/sync_routing_from_sharepoint.py`
>
> เวลาทุกคอลัมน์ในตารางเหล่านี้เก็บเป็นเวลาไทย (ICT, UTC+7)

---

## 0. ความต่างแบบ 1 บรรทัด

| log | โมเดล | ตอบคำถาม | จำนวนแถว |
|---|---|---|---|
| `approval_status` | **current-state** (ทับของเก่า) | "ตอนนี้การ์ดนี้สถานะอะไร" | 1 แถวต่อการ์ด (1 บริษัท = 1 การ์ดต่อรอบ) |
| `approval_log` | **event log** (idempotent, 1 แถวต่อ `event_id`) | "ใครกด approve/reject เมื่อไร ประมวลผลสำเร็จไหม" | โตตามจำนวน callback ที่ผ่านการตรวจสิทธิ์ |
| `scan_load_log` | **activity log** (append) | "แต่ละรอบ merge/closure/snapshot ทำอะไรกับ target" | โตเร็วสุด |
| `ops.source_load_status` | **current-state** (ทับ) | "source/บริษัทนี้โหลดล่าสุดเมื่อไร ผลอะไร" | 1 แถวต่อ (source, company) |
| `routing_rule_history` | **change log** (append) | "ใครเปลี่ยน owner/admin ของบริษัทนี้เมื่อไร" | 1 แถวต่อการเปลี่ยน |

---

# 1. `approval.approval_status` — state machine ของการ์ด

**PK** `(cycle_id, request_id)` · unique index `UX_status_one_card_per_company (cycle_id, source_key, routing_value)` (1 บริษัท = 1 การ์ดต่อรอบ)
`request_id` ประกอบจาก `source_key:routing_value` เสมอ (`build_request_id`)

## 1.1 ค่าที่เป็นไปได้

| คอลัมน์ | ค่า |
|---|---|
| `status` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED` (flow ยกเลิกถูกถอดแล้ว) |
| `action` | `SENT` (ส่งครั้งแรก), `RESEND` (resend / resubmit / manual resend; escalate เดิมเลิกใช้), `EXPIRED`, `RESPONDED` |
| `load_status` | NULL (ยังไม่เกี่ยวกับการโหลด), `LOADED`, `SUPERSEDED`, `SKIPPED_EMPTY_SOURCE`, `SKIPPED_OLDER_CYCLE` (สถานะสุดท้าย ไม่นับ fail), `FAILED` |
| `sent_to` | NULL (ไม่ได้ส่ง เช่น `--no-send`), `OWNER,ADMIN`, `OWNER`, `ADMIN` (CHECK `CK_approval_status_sent_to`) |
| `responder_role` | `OWNER`, `ADMIN` (NULL = ยังไม่มีใครกด) |
| `source_system` | `NON_SAP`, `SAP` (ประทับตอนส่งการ์ด; ใช้เลือกตาราง target ตอน merge) |

## 1.2 ลอจิกการเขียน

| ตอน | โดย | ทำอะไรกับแถว |
|---|---|---|
| ส่งครั้งแรก | `register_send` (หลังยิง Power Automate สำเร็จ) | **INSERT** `status = PENDING`, `card_version = 1`, `resend_count = 0`, `waiting` = UPN ของ owner, `action = SENT`, `event_id` = event ของผู้รับคนแรกที่ PA รับการ์ดจริง (`--no-send` = คนแรกในรายชื่อ), `sent_to` = บทบาทที่ PA รับจริง แล้วเติม `company_name` จาก `routing_rule` |
| resend หลังหมดอายุ (escalate เลิกใช้) | `register_send` ที่เรียกจาก `send_card` | **UPDATE ทับ**: `status = PENDING`, `card_version` ใหม่, `event_id`, `notified_at`, `expires_at`, `record_count`, `resend_count + 1`, ล้าง `responded_at` / `responded_by` / `responder_role` / `load_status` / `loaded_at`, `waiting` = owner, `action = RESEND` `escalated_at` ล้างเป็น NULL guard: ต้องยังเป็น `card_version` + `status` ที่ caller mark ไว้ (EXPIRED สำหรับ resend) ไม่ตรง = `RaceLostError` ไม่เขียนทับ |
| resubmit (REJECTED / EXPIRED) | `src/resubmit_card.py` → `send_card` → `register_send` | UPDATE ทับแบบเดียวกัน (`card_version + 1`, `status = PENDING`, `resend_count + 1`, `action = RESEND`, ล้าง `responder_role` / `responded_by` / `load_status`) guard ด้วย status+version เดิม ไม่ตรง = `RACE_LOST` (ไม่เขียน) ผู้ดูแลสั่งมือเท่านั้น |
| manual resend (การ์ดยัง PENDING) | `bump_for_manual_resend` | UPDATE `card_version + 1`, `resend_count + 1`, ล้าง `responded_*`, `responder_role`, `load_status`, `loaded_at`, `escalated_at`, `action = RESEND` ก่อนส่งการ์ดใหม่ guard: ต้อง PENDING + version ตรง |
| กด Approve/Reject | `mark_decision` (callback) | **conditional UPDATE** `WHERE status = PENDING AND card_version = ? AND (expires_at IS NULL OR expires_at > responded_at)` ผ่าน: `status` = APPROVED/REJECTED, `responded_by`, `responded_at`, `responder_role`, `waiting = NULL`, `action = RESPONDED` ไม่ผ่านคืน `STALE_CARD` / `NOT_PENDING` / `EXPIRED` โดยไม่เปลี่ยนแถว |
| หมดอายุ | `mark_expired` | conditional UPDATE `WHERE status = PENDING AND card_version = ?` → `EXPIRED`, `waiting = NULL`, `action = EXPIRED` |
| escalate (legacy ใช้มือเท่านั้น ไม่มี job) | `mark_escalated` | conditional UPDATE `escalated_at = now` `WHERE status = PENDING AND card_version = ? AND escalated_at IS NULL` (เท่านั้น ยังไม่เปลี่ยน card_version/action) แล้ว `send_card` ส่งการ์ด admin-only ที่ `card_version + 1` และ `register_send` ทับแถว |
| scan วันที่ 1 | `scan_unified._set_load_status` | UPDATE `load_status` (`LOADED` ใส่ `loaded_at` ด้วย) |

หมายเหตุ
- (legacy) `mark_escalated` ตั้ง `escalated_at` ก่อนส่งการ์ด ถ้าส่งไม่สำเร็จ แถวคง `escalated_at` ไว้ (job จะไม่ escalate ซ้ำ) และบันทึก error ใน output ของ job
- escalate ส่งการ์ด **เฉพาะ admin** ที่ `card_version + 1` การ์ด owner ใบเดิม (version เดิม) จึงเป็น `STALE_CARD` เมื่อกด จึงเลิกใช้ ส่วน resend หลังหมดอายุ, `resubmit_card` และ `send_monthly` ส่งหา owner และ admin พร้อมกัน
- `register_send` (resend / resubmit) และ `bump_for_manual_resend` ล้าง `responder_role` ทุกครั้ง การ์ด PENDING ใหม่จึงไม่แสดง role ของผู้กดรอบก่อน (ใครกดเก็บไว้ใน `approval_log`)

## 1.3 แต่ละคอลัมน์

| คอลัมน์ | ใครเขียน | ความหมาย |
|---|---|---|
| `cycle_id` | send (PK) | รอบ `YYYY-MM` ที่ใช้ตอนส่ง (`send_monthly` ใช้เดือนปัจจุบัน) |
| `request_id` | send (PK) | `source_key:routing_value` |
| `source_system` | send | `NON_SAP` / `SAP` (`routing_rule.source_system` ถ้าไม่ตั้งใช้ของ `source_registry`) |
| `status` | send / callback / expire | สถานะปัจจุบัน |
| `card_version` | send / resend | เวอร์ชันการ์ด ใบที่ version ไม่ตรงกับในแถวกดไม่ได้ (`STALE_CARD`) และ merge ใช้ snapshot ของ version ที่ APPROVED |
| `event_id` | send | event id ของการ์ดที่ส่งให้ผู้รับคนแรกที่ PA รับจริง (ปกติ owner; ถ้าส่งถึง owner ไม่สำเร็จแต่ถึง admin จะเป็นของ admin) ผู้รับอื่นมี `event_id` ของตัวเองซึ่งไปปรากฏที่ `approval_log` เมื่อกด |
| `sent_to` | send / resend | ผู้รับที่ PA รับการ์ดใบล่าสุดจริง `OWNER,ADMIN` / `OWNER` / `ADMIN` (NULL = ไม่ได้ส่ง) ถ้า `ADMIN` อย่างเดียว แถวยัง PENDING แต่ owner ไม่เห็นการ์ด (`send_card` พิมพ์ `[WARN]`) เขียนใน `register_send` ทั้งส่งครั้งแรกและ resend/resubmit |
| `notified_at` | send | ส่งการ์ดเมื่อไร |
| `expires_at` | send | `now + expiry_hours` (default 24 ชม.) `expire_and_resend` หา PENDING ที่ `now >= expires_at` |
| `responded_at` | callback | เวลาที่ endpoint รับการกด (ICT) ใช้เป็นเกณฑ์ cutoff ของ `scan_unified` |
| `responded_by` | callback | อีเมล/UPN ของคนที่กด (ไม่ใช่ "รอใคร" ดู `waiting`) |
| `record_count` | send | จำนวนแถวใน snapshot (`header.row_count`) |
| `target_table` | send | `routing_rule.target_table` (ข้อมูลอ้างอิง ตาราง target จริงเลือกจาก `source_system`) |
| `source_key` | send | source ของการ์ด (scope ของ merge) |
| `routing_value` | send | รหัสบริษัท (scope ของ merge) |
| `source_table` | send | `source_registry.source_table` |
| `resend_count` | resend (+1) | ส่งซ้ำกี่ครั้ง |
| `escalated_at` | escalate (legacy) | ถูก escalate ให้ admin เมื่อไร; ยังอยู่ใน schema แต่ไม่มี job ตั้งเวลาเขียนแล้ว |
| `responder_role` | callback | OWNER / ADMIN ผู้กดจริง |
| `waiting` | send / resend | UPN ของ owner เมื่อการ์ดเป็น PENDING (NULL เมื่อจบแล้ว) (escalate เดิมก็ยังเป็น owner) |
| `action` | ทุก transition | เหตุการณ์ล่าสุด |
| `load_status` | scan | ผลการโหลดเข้า target (`SKIPPED_OLDER_CYCLE` เมื่อ merge ได้ `REJECTED_OLDER_CYCLE`) |
| `loaded_at` | scan | โหลดเข้า target เมื่อไร (เมื่อ `LOADED`) |
| `updated_at` | ทุก UPDATE | แก้ล่าสุดเมื่อไร (DEFAULT ทำงานตอน INSERT เท่านั้น ตอน UPDATE โค้ดตั้งเอง) |
| `company_name` | send | ชื่อบริษัทจาก `routing_rule.company_name` (สำเนาไว้ให้ report) |

> `schema.sql` ปัจจุบันไม่มีคอลัมน์ `comment`, `approval_type`, `load_batch_key` ใน `approval_status` และโค้ดไม่ใช้

---

# 2. `approval.approval_log` — audit + idempotency ของ callback

**PK** `event_id` · 1 แถวต่อ event ที่ผ่านการตรวจสิทธิ์และ claim สำเร็จ

## 2.1 ลอจิกการเขียน — lifecycle ของแถวเดียว

แถวถูก INSERT ครั้งเดียวตอน `claim` แล้ว UPDATE `processing_status` ของแถวเดิม (ไม่เพิ่มแถวต่อ event)

```
claim(event)
  ├─ ไม่เคยมี event_id            -> INSERT processing_status=PROCESSING, retry_count=0       -> True
  ├─ มีแล้ว แต่ request/decision/responder ต่างจากเดิม -> ValueError (callback ตอบ HTTP 400)
  ├─ มีแล้ว status = COMPLETED หรือ IGNORED          -> False (DUPLICATE_IGNORED)
  ├─ มีแล้ว status = PROCESSING อายุ < 300 วินาที     -> False (DUPLICATE_IGNORED)
  └─ มีแล้ว status = FAILED หรือ PROCESSING ค้าง >= 300 วินาที
       -> UPDATE (เฉพาะถ้า status ยังเท่าเดิม) เป็น PROCESSING, retry_count + 1,
          error_type = NULL, received_at = now      -> True ถ้า rowcount = 1 (ได้รับช่วง)

complete(event)  -> UPDATE COMPLETED, processed_at = now, error_type = NULL
ignore(event, reason) -> UPDATE IGNORED, processed_at = now, error_type = reason (NOT_PENDING / STALE_CARD / EXPIRED)
fail(event, type)     -> UPDATE FAILED, processed_at = now, error_type = ชื่อ exception class
```

**ลำดับใน `callback_app.py`:** auth → validate → ตรวจสิทธิ์ (ไม่ผ่านไม่เขียน `approval_log`) → **claim** → `mark_decision` → `complete` / `ignore` / `fail`
claim มาก่อน stamp เสมอ

| เหตุการณ์ | ผลที่ response | `processing_status` สุดท้าย |
|---|---|---|
| stamp สำเร็จ | `COMPLETED` | `COMPLETED` |
| stamp ได้ `NOT_PENDING` แต่แถวการ์ดเก็บคำตัดสินนี้ไว้แล้ว (APPROVED/REJECTED ตรง decision, `card_version`, `responded_by` ไม่สนตัวพิมพ์, `responder_role` เดียวกัน) เช่น รอบก่อน stamp ผ่านแต่ `complete()` ล้ม แล้ว PA retry | `COMPLETED` + `"note": "already recorded"` | `COMPLETED` (ปิดแถวด้วย `complete()`) |
| stamp ไม่ผ่าน (`STALE_CARD`, `NOT_PENDING`, `EXPIRED`) | `REJECTED_STAMP` + `reason` | `IGNORED`, `error_type` = reason |
| กดซ้ำ / event เดิมที่จบแล้ว | `DUPLICATE_IGNORED` | ไม่เปลี่ยน |
| ไม่มีสิทธิ์ (`UNKNOWN_REQUEST`, `NO_ROUTING_CONFIG`, `NOT_OWNER_OR_ADMIN`) | `UNAUTHORIZED_RESPONDER` + `reason` | ไม่มีแถว |
| stamp / complete พัง | HTTP 500 | `FAILED`, `error_type` = ชื่อ class |

`IGNORED` (ดู `sql/migrate_approval_log_ignored.sql`) แทนการเขียน `COMPLETED` ให้การกดที่ไม่มีผล เพื่อไม่ให้ log ดูเหมือนว่า decision นั้นถูกใช้ constraint `CK_approval_log_proc_status` อนุญาต `PROCESSING`, `COMPLETED`, `FAILED`, `IGNORED`

## 2.2 แต่ละคอลัมน์

| คอลัมน์ | ใครเขียน | ความหมาย |
|---|---|---|
| `event_id` | claim (PK) | id ของ callback กุญแจ idempotency (การ์ดที่ส่งหา owner กับ admin มี `event_id` คนละตัว) |
| `request_id` | claim | ผูกกลับหาแถวใน `approval_status` |
| `cycle_id` | claim | รอบ |
| `card_version` | claim | เวอร์ชันการ์ดที่ event นี้อ้างถึง |
| `decision` | claim | `APPROVE` / `REJECT` |
| `responded_by` | claim | อีเมล/UPN ของผู้กด (จาก payload `responder_email`) |
| `responded_at` | claim | เวลาที่ endpoint รับการกด (ICT) |
| `received_at` | claim (retry จะ reset) | เวลารับ event ใช้เป็นอายุของ `PROCESSING` (300 วินาที) และเป็น anchor ของ retention |
| `source_key`, `routing_value` | claim | scope จาก payload (เก็บเป็นข้อมูลอ้างอิง การตรวจสิทธิ์ใช้ scope จาก `approval_status`) |
| `processing_status` | claim / complete / ignore / fail | `PROCESSING` → `COMPLETED` / `IGNORED` / `FAILED` |
| `processed_at` | complete / ignore / fail | ประมวลผลจบเมื่อไร |
| `error_type` | ignore / fail | `IGNORED`: เหตุผล (`NOT_PENDING` / `STALE_CARD` / `EXPIRED`) · `FAILED`: ชื่อ exception class ตัดเหลือ `A-Za-z0-9_.` ไม่เกิน 200 ตัว ไม่เก็บข้อความ error |
| `retry_count` | claim (+1 ตอนรับช่วง) | event นี้ถูก retry กี่ครั้ง |
| `responder_role` | claim | `OWNER` / `ADMIN` (resolve จาก `routing_rule`) |
| `acted_on_behalf_of` | claim | ถ้า ADMIN กด = UPN ของ owner (NULL ถ้า owner กดเอง) |

> คอลัมน์ `context_json` และ `error_message` ถูกถอดออกแล้ว (`sql/migrate_approval_log_drop_context_errmsg.sql`)

---

# 3. `approval.scan_load_log` — activity log ของ merge / closure / snapshot

**PK** `log_id` (IDENTITY) · INSERT อย่างเดียว (ลบเฉพาะโดย retention ตาม `finished_at`)

## 3.1 ลอจิกการเขียน

| ผู้เขียน | เมื่อไร | `run_id` | `request_id` | `company_code` / `source_key` |
|---|---|---|---|---|
| `unified_load.merge_one` | ทุกครั้งที่จบ (สำเร็จ ข้าม หรือล้ม) 1 แถวต่อครั้ง | `unified:<cycle>` | `request_id` ของการ์ด (`source:company`) | บริษัท / source |
| `unified_load.run_closures` (ผ่าน `merge_one(is_closing_run=True)`) | ปิดบริษัท | `unified:<cycle>` | `source:company` | บริษัท / source |
| `snapshot_unified.snapshot` | บล็อก / ข้าม / สำเร็จ / ล้มบางกรณี | `snapshot:<cycle>` | ชื่อตาราง เช่น `NON_SAP_202701` | NULL / NULL |

- ไม่มีค่า `run_id` แบบ uuid `run_id` ไม่ได้จัดกลุ่มรอบ `scan_unified` ครั้งเดียว แต่ใช้ `cycle_id` + `finished_at` แทน
- ไม่มี UPDATE/DELETE ในโค้ดปกติ 1 แถว = 1 ครั้งที่ทำงาน
- `started_at` ตั้งเป็นเวลา ณ ตอนเขียนแถว (ไม่ใช่เวลาเริ่มต้นของ merge) `finished_at` ใช้ default ของตาราง (ICT) ทั้งสองจึงใกล้เคียงกัน
- `SNAPSHOT_FAILED` จากการขอ applock ไม่ได้ ไม่ถูกเขียนลง log (พิมพ์ที่ stderr และคืนผลเท่านั้น)

## 3.2 แต่ละคอลัมน์

| คอลัมน์ | ความหมาย |
|---|---|
| `log_id` | PK |
| `run_id` | `unified:<cycle>` หรือ `snapshot:<cycle>` |
| `cycle_id` | รอบที่ทำ |
| `request_id` | ดูตารางข้างบน |
| `company_code` | บริษัท (NULL สำหรับ snapshot) collation `Latin1_General_100_CS_AS` |
| `source_key` | source (NULL สำหรับ snapshot) |
| `result` | ผลลัพธ์ ดูหัวข้อ 3.3 |
| `source_count` | จำนวนแถวใน snapshot ที่ merge อ่าน (0 เมื่อล้มก่อนนับ / closure; NULL สำหรับ snapshot รายเดือน) |
| `active_before` | จำนวนแถว `is_active = 1` (และ ACTIVE) ใน target ก่อนทำ (merge) · จำนวนแถว `is_active = 1` ของ target (snapshot รายเดือน) · 0 เมื่อล้มก่อนนับ |
| `inserted_count` | จำนวนแถวที่ insert: merge = key ใหม่ **รวม** เวอร์ชันใหม่ของแถวที่เปลี่ยน/กลับมาจาก DELETED · snapshot รายเดือน = จำนวนแถวในตาราง snapshot |
| `updated_count` | จำนวนเวอร์ชันเก่าที่ถูกปิดเพราะ `row_hash` เปลี่ยน (หรือแถว DELETED ที่กลับมา) ดังนั้นจำนวน key ใหม่จริง ≈ `inserted_count − updated_count` |
| `deleted_count` | จำนวนแถวที่ถูกมาร์ค DELETED (หายจาก snapshot) หรือจำนวนที่ปิดตอน `CLOSED` |
| `nochange_count` | `max(source_count − inserted_count, 0)` (merge) |
| `dry_run` | เขียนเป็น 0 เสมอในโค้ดปัจจุบัน (คอลัมน์คงไว้เพราะ view SLA และ guard กรองด้วย `dry_run = 0`) |
| `post_snapshot` | 1 = ตอน merge มีตาราง snapshot รายเดือนของ cycle นี้อยู่แล้ว (approve/merge ช้ากว่าภาพสิ้นเดือน) |
| `error_message` | merge: `FAILED_EXCEPTION` = `ชื่อ exception class` หรือ `ชื่อ class (SQLSTATE xxxxx)`; ผลอื่นเป็นข้อความสั้นของ guard เช่น `ไม่มี routing_rule`, `cycle X < last Y`, `ไม่มี snapshot ของ cv=N`, `rows=N != header.row_count=M`, `N rows NULL key`, `duplicate business_key in snapshot`, `delete N/M เกินเกณฑ์`, `applock rc=N`; `NO_CONFIG` จากคอลัมน์ไม่ตรงมีรายชื่อคอลัมน์ที่ต่าง · snapshot: ต่อกันด้วย ` \| ` จาก `FORCED`, `blocked=<source/company,...>`, `count_mismatch target_active=N snapshot=M`, `mixed WIDE + CANONICAL sources in one system`, `PK failed: <class>` ไม่มีค่าข้อมูลแถวของ HR |
| `source_as_of` | `MAX(source_as_of)` ของ snapshot ที่ merge (= `_load_at` ของ `hr`) NULL ใน closure/snapshot รายเดือน |
| `started_at`, `finished_at` | ดูหัวข้อ 3.1 |

## 3.3 ค่า `result`

| result | เขียนโดย | ความหมาย |
|---|---|---|
| `LOADED` | merge | merge สำเร็จ |
| `CLOSED` | closure | ปิดบริษัท (ข้าม threshold) |
| `SKIPPED_EMPTY_SOURCE` | merge | snapshot 0 แถว target ไม่ถูกแตะ |
| `REJECTED_OLDER_CYCLE` | merge | cycle เก่ากว่า `last_cycle_id` ของคู่นั้น (`approval_status.load_status` = `SKIPPED_OLDER_CYCLE` ไม่นับ fail) |
| `NO_CONFIG` | merge | ไม่มี registry/rule active หรือ snapshot กับ target คอลัมน์ไม่ตรงกัน |
| `FAILED_NO_SNAPSHOT` | merge | ไม่มี header ของ `card_version` ที่อนุมัติ |
| `FAILED_SNAPSHOT_INCOMPLETE` | merge | จำนวนแถวจริง ≠ `header.row_count` |
| `FAILED_DQ` | merge | key NULL / ซ้ำใน snapshot |
| `FAILED_DELETE_THRESHOLD` | merge | จะลบเกิน `SCAN_DELETE_PCT` / `SCAN_DELETE_MIN` หรือ `source_registry.delete_threshold_pct` |
| `FAILED_LOCK` | merge | ขอ applock `NSMERGE_<source>_<company>` ไม่ได้ |
| `FAILED_EXCEPTION` | merge | exception (rollback แล้ว) |
| `SNAPSHOT` | snapshot รายเดือน | ถ่ายสำเร็จ |
| `SNAPSHOT_SKIPPED` | snapshot รายเดือน | ตารางของเดือนนั้นมีอยู่แล้วและไม่ใช้ `--overwrite` |
| `SNAPSHOT_BLOCKED` | snapshot รายเดือน | guard ไม่ผ่าน (กลุ่ม A/B/C; กลุ่ม A แสดงสถานะการ์ดของแต่ละคู่ใน `error_message`) หรือระบบมี source WIDE ปน CANONICAL |
| `SNAPSHOT_FAILED` | snapshot รายเดือน | เพิ่ม PK ไม่สำเร็จ |

constraint `CK_scan_load_log_result` อนุญาตค่าข้างต้นและ pattern `FAILED[_]%` (ปัจจุบันไม่รวม `DRY_RUN` / `BAD_CONFIG` ซึ่งถูกถอดใน `migrate_scan_load_log_result_drop_badcfg_dryrun.sql`)
`SNAPSHOT_NOT_APPLICABLE` และ `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` เป็นผลใน output ของ `snapshot_all` / `scan_unified` ไม่ถูกเขียนลงตาราง

---

# 4. `ops.source_load_status` — freshness ล่าสุดต่อคู่

**PK** `(source_key, company_code)` · ทับค่าล่าสุด

| คอลัมน์ | ความหมาย |
|---|---|
| `last_cycle_id` | รอบล่าสุดที่โหลดผ่าน (ไม่ถอยหลัง: เขียนเมื่อ cycle ใหม่ `>=` ค่าเดิม) ใช้เป็น cycle guard |
| `last_result` | ผลล่าสุดของ merge ที่เขียนเข้าตารางนี้ |
| `last_loaded_at` | เวลาที่โหลดสำเร็จครั้งล่าสุด |
| `last_attempt_at` | เวลาที่พยายามครั้งล่าสุด |
| `source_as_of` | `_load_at` ล่าสุดของข้อมูลใน snapshot ที่โหลด |
| `active_rows` | จำนวนแถว ACTIVE ของคู่นี้ใน target หลังโหลด |

| ผลของ merge | การเขียน |
|---|---|
| `LOADED`, `SKIPPED_EMPTY_SOURCE`, `CLOSED` | upsert ทุกคอลัมน์ (`last_loaded_at` = `last_attempt_at` = เวลา merge) |
| `FAILED_LOCK`, `FAILED_NO_SNAPSHOT`, `FAILED_SNAPSHOT_INCOMPLETE`, `FAILED_DQ`, `FAILED_DELETE_THRESHOLD` | upsert เฉพาะ `last_result` + `last_attempt_at` (สร้างแถวถ้ายังไม่มี) |
| `FAILED_EXCEPTION` | UPDATE `last_result` + `last_attempt_at` ของแถวที่มีอยู่แล้ว (ไม่สร้างแถว) |
| `NO_CONFIG`, `REJECTED_OLDER_CYCLE` | ไม่เขียน |

view: `ops.v_source_freshness` (flag `NEVER_LOADED` / `CLOSED` / `FAILING` / `STALE` / `OK` ครอบคลุมทั้ง NON_SAP และ SAP มีคอลัมน์ `source_system = COALESCE(routing_rule.source_system, source_registry.source_system)`), `ops.v_source_sla_history` (รายรอบจาก `scan_load_log`) ดูนิยามใน `docs/unified_operations_guide.md` หัวข้อ 2

---

# 5. `approval.routing_rule_history` — ประวัติการเปลี่ยน owner/admin

**PK** `history_id` · INSERT อย่างเดียว · เขียนโดย `sync_routing_from_sharepoint.py` ใน transaction เดียวกับการ INSERT/UPDATE `routing_rule` (ล้มทั้งชุดถ้ามี error)

| คอลัมน์ | ความหมาย |
|---|---|
| `history_id` | PK |
| `source_key`, `routing_value` | บริษัทที่เปลี่ยน |
| `change_type` | `INSERT` (rule ใหม่), `UPDATE` (owner/admin/object id/ชื่อบริษัท/ระบบ/target ต่างจากเดิม), `DEACTIVATE` (active → ปิด จากแถว List ที่ `Active = No` หรือจาก `--deactivate-missing`) |
| `old_approver_upn`, `new_approver_upn` | owner ก่อน/หลัง (INSERT: old เป็น NULL) |
| `old_admin_upn`, `new_admin_upn` | admin ก่อน/หลัง |
| `old_active`, `new_active` | active ก่อน/หลัง (INSERT: old เป็น NULL; DEACTIVATE จาก missing: new = 0) |
| `changed_by` | ผู้แก้ล่าสุดของแถวใน SharePoint List (`Modified By`) หรือ `sync:deactivate-missing` |
| `sp_item_id` | id ของแถวใน SharePoint List (NULL เมื่อ deactivate-missing) |
| `synced_at` | เวลา sync (ICT) |

- แถว List ที่ถูกปฏิเสธ (validation / ไม่พบข้อมูลใน `hr` / เปลี่ยน System / ซ้ำ) ไม่แตะ `routing_rule` และไม่เขียน history เหตุผลเขียนที่คอลัมน์ `SyncStatus` / `SyncMessage` ของแถวใน List
- เมื่อ owner/admin เปลี่ยนขณะมีการ์ด PENDING ของบริษัทนั้น sync พิมพ์คำเตือน (การ์ดใบเดิมไม่ถูกส่งใหม่ให้ผู้รับใหม่ ต้อง resend เอง) และ callback ตรวจสิทธิ์จาก `routing_rule` ปัจจุบัน

---

# 6. Snapshot ตอนส่งการ์ด — header + rows (ไม่ใช่ log แต่ใช้ตรวจย้อนหลัง)

ภาพที่ผู้อนุมัติเห็นเก็บใน 2 ตารางคู่กัน (ดีไซน์เต็ม: `docs/design_approval_snapshot.md`)

| ตาราง | 1 แถว = | เก็บอะไร |
|---|---|---|
| `approval_snapshot_header` | 1 การ์ด (cycle, source, company, card_version) | สรุป: `row_count`, `captured_at`, `request_id` ไม่เก็บข้อมูลพนักงาน |
| `approval_snapshot_non_sap` / `approval_snapshot_sap` | 1 record | key + คอลัมน์ข้อมูลของ `hr` ทั้งหมด (NON_SAP 69 / SAP 312 คอลัมน์) ชี้ header ด้วย `snapshot_header_id` |
| `approval_snapshot` | — | **legacy (CANONICAL, only used by old tests)** แบบ 7 คอลัมน์ |

**ทำไมต้องมี header:** บริษัทที่ไม่มีแถวใน `hr` ตอนส่งจะไม่มีแถวในตาราง rows เลย ทำให้ merge แยก "ถ่ายแล้วว่างจริง" ออกจาก "ยังไม่เคยถ่าย" ไม่ได้ header แยกให้

| กรณี | header | ผล merge |
|---|---|---|
| ถ่ายแล้ว ว่างจริง | มี `row_count = 0` | `SKIPPED_EMPTY_SOURCE` |
| ไม่เคยถ่าย | ไม่มี | `FAILED_NO_SNAPSHOT` |
| แถวจริง ≠ `row_count` | มี | `FAILED_SNAPSHOT_INCOMPLETE` |

header ยังมี `UQ_snaph_scope` กัน clone ซ้ำ และ `captured_at` เป็น anchor ของ retention

---

# 7. Retention (`src/retention_purge.py`, รายวัน 04:00)

| ตาราง | anchor | เงื่อนไขลบ |
|---|---|---|
| `scan_load_log` | `finished_at` | เก่ากว่า cutoff |
| `approval_log` | `received_at` | เก่ากว่า cutoff |
| `approval_snapshot_header` + rows (ทุกตาราง snapshot) | `captured_at` | เก่ากว่า cutoff **และ** request จบ lifecycle: `status` เป็น REJECTED / EXPIRED หรือ (APPROVED และ `load_status = 'LOADED'`); การ์ด `SKIPPED_OLDER_CYCLE`/`SUPERSEDED`/`FAILED` ไม่ถูกลบ |

cutoff = `RETENTION_DAYS` (default 365 วัน ขั้นต่ำ 30 วัน ต่ำกว่านี้ปฏิเสธ) ลบทีละ batch (default 5000) `--dry-run` นับอย่างเดียว
`approval_status`, `ops.source_load_status`, `routing_rule_history` ไม่ถูกลบ

---

# 8. เลือกดู log ไหนเมื่ออยากรู้อะไร

| อยากรู้ | ดูที่ | คอลัมน์หลัก |
|---|---|---|
| ตอนนี้การ์ดสถานะอะไร / โหลดเข้า target ยัง | `approval_status` | `status`, `action`, `load_status`, `card_version` |
| การ์ด PENDING รอใคร | `approval_status` | `waiting` (`WHERE status = 'PENDING'`) |
| ใครกด approve/reject เมื่อไร กดแทนใคร | `approval_log` | `responded_by`, `responder_role`, `acted_on_behalf_of`, `decision`, `responded_at` |
| callback ถูกประมวลผลสำเร็จไหม / ถูกเมินเพราะอะไร | `approval_log` | `processing_status`, `error_type`, `retry_count` |
| ใครเปลี่ยน owner/admin ของบริษัทเมื่อไร | `routing_rule_history` | `change_type`, `old_*` / `new_*`, `changed_by`, `synced_at` |
| รอบ merge นี้เปลี่ยน target กี่แถว | `scan_load_log` | `result`, `inserted_count`, `updated_count`, `deleted_count`, `nochange_count` |
| merge ล้มเพราะอะไร | `scan_load_log` | `result` (`FAILED_*`), `error_message` |
| source ไหน merge ล่าสุดล้ม | `ops.source_load_status` / `ops.v_source_freshness` | `last_result`, `freshness_flag = FAILING` (view ครอบคลุม NON_SAP และ SAP) |
| source ไหนสด/เก่า/ปิด | `ops.v_source_freshness` | `freshness_flag` |
| source ไหนไม่ถูกตัดสินใจทั้งรอบ (lapse) | `approval_status` | `status = 'EXPIRED'` ค้างหลังวันที่ 1 ของเดือนถัดจาก cycle, `resend_count` |
| ภาพ snapshot รายเดือนครบไหม / ทำไมถูกบล็อก | `scan_load_log` | `result LIKE 'SNAPSHOT%'`, `error_message` (`blocked=...`) |
| ภาพที่ผู้อนุมัติเห็นมีกี่แถว | `approval_snapshot_header` | `row_count` |

ประวัติเต็มของ 1 request (3 ตาราง): `py run/_show_request.py <request_id> [cycle_id]`
