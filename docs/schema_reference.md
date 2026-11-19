# Schema Reference — datatank_thai (Azure SQL)

อธิบายทุกตาราง/view ที่ระบบ Approval สร้างหรืออ่าน: ใช้ทำอะไร, คอลัมน์, constraint
และกลไก merge / snapshot ของ layout WIDE (layout เดียวที่ใช้งานจริง)

> DDL จริงอยู่ที่ `sql/*.sql` (schema.sql + migrate_*.sql + ops_freshness.sql + approval_snapshot.sql + wide_non_sap.sql + wide_sap.sql)
> ภาพรวม flow: `docs/system_overview.md` · โครง WIDE: `docs/wide_layout.md` · ดีไซน์ merge: `docs/design_unified_target.md`
> เวลาทุกคอลัมน์ใน DB เป็นเวลาไทย (ICT = UTC+7) default = `DATEADD(HOUR,7,SYSUTCDATETIME())`
> key ที่เทียบตรงตัว (`source_key`, `company_code`, `routing_value`, `request_id`, `cycle_id` ของ approval_status/log, `event_id`) เป็น `Latin1_General_100_CS_AS`
> และมี CHECK กัน trailing space (`DATALENGTH = DATALENGTH(RTRIM)`) ในตารางกลุ่ม A/B

---

## 0. ภาพรวม

| กลุ่ม | ตาราง / view | schema | สถานะ |
|---|---|---|---|
| A. Approval (state machine การ์ด) | `approval_status`, `approval_log`, `scan_load_log`, `approval_snapshot_header` | approval | ใช้งาน |
| A. ภาพข้อมูลตอนส่งการ์ด | `approval_snapshot_non_sap`, `approval_snapshot_sap` | approval | ใช้งาน (WIDE) |
| B. Config | `source_registry`, `routing_rule`, `routing_rule_history` | approval | ใช้งาน |
| C. ตารางรวมปลายทาง | `dbo.non_sap_target`, `dbo.sap_target` | dbo | ใช้งาน (WIDE, SCD type 2) |
| C. snapshot รายเดือน | `dbo.NON_SAP_<yyyyMM>`, `dbo.SAP_<yyyyMM>` | dbo | ใช้งาน |
| C. freshness | `ops.source_load_status`, `ops.v_source_freshness`, `ops.v_source_sla_history`, `ops.v_approved_latest_per_company`, `ops.v_approved_latest_per_company_cycle` | ops | ใช้งาน |
| Legacy (CANONICAL 7 คอลัมน์) | `approval.approval_snapshot`, `dbo.non_sap_target_old7`, `dbo.sap_target_old7`, `dbo.ods_*`, `dbo.hr_position`, `dbo.hr_position_target`, `approval.target_field_map` | approval / dbo | ไม่มี source ใช้ เหลือไว้ให้เทสต์เดิม (ข้อ 12) |

ข้อมูลต้นทาง (ไม่ได้สร้างโดยระบบนี้): schema `hr` ใน `datatank_thai` ที่ทีมโหลด HR ดูแล
- ตาราง `hr.non_sap_<name>` (72 คอลัมน์) และ `hr.sap_<company code>` (315 คอลัมน์)
- view "load ล่าสุด" `hr.v_non_sap_<name>` / `hr.v_sap_<code>` (แถวที่ `_load_at` = MAX)
- 1 view = 1 source: `NON_SAP_<NAME>` (business key `scg_employee_id`) หรือ `SAP_<code>` (business key `personnel_number`)

ER diagram (ความสัมพันธ์หลัก)

```mermaid
erDiagram
    source_registry ||--o{ routing_rule : "source_key (FK)"
    source_registry ||--o{ non_sap_target : "source_key (FK)"
    source_registry ||--o{ sap_target : "source_key (FK)"
    routing_rule ||--o{ routing_rule_history : "source_key+routing_value (ไม่มี FK)"
    routing_rule ||--o{ approval_status : "source_key+routing_value (ไม่มี FK)"
    approval_status ||--o{ approval_log : "cycle_id+request_id (ไม่มี FK)"
    approval_status ||--o| approval_snapshot_header : "cycle+source+company+card_version (ไม่มี FK)"
    approval_snapshot_header ||--o{ approval_snapshot_non_sap : "snapshot_header_id (FK)"
    approval_snapshot_header ||--o{ approval_snapshot_sap : "snapshot_header_id (FK)"
    approval_snapshot_non_sap ||..o{ non_sap_target : "merge อ่านจาก snapshot"
    approval_snapshot_sap ||..o{ sap_target : "merge อ่านจาก snapshot"
    non_sap_target ||..o| NON_SAP_yyyyMM : "copy is_active=1"
    sap_target ||..o| SAP_yyyyMM : "copy is_active=1"
    source_load_status ||..|| v_source_freshness : "แปลงเป็น flag"
    scan_load_log ||..|| v_source_sla_history : "ประวัติ SLA"
```

เฉพาะเส้นที่มี "(FK)" เป็น foreign key จริงใน DB ส่วน `source_load_status` และ `scan_load_log` อ้าง (source_key, company_code) โดยไม่มี FK

การไหลของข้อมูล
```
วันที่ 25  send_monthly -> clone_on_send (hr.v_* -> approval_snapshot_<system> + header) -> Excel -> การ์ด -> approval_status PENDING
กด Approve -> callback -> approval_status APPROVED (approval_log บันทึก event)
วันที่ 1   scan_unified -> merge_one (อ่านจาก snapshot) -> dbo.non_sap_target / dbo.sap_target
                        -> closures -> snapshot รายเดือน dbo.NON_SAP_<yyyyMM> / dbo.SAP_<yyyyMM>
```

---

# กลุ่ม A — Approval

## 1. `approval.approval_status` — สถานะการ์ด (ศูนย์กลาง)
1 แถว = 1 การ์ด (ต่อบริษัทต่อรอบ) · PK `(cycle_id, request_id)`
`request_id` = `<source_key>:<company>` (ประกอบโดย `send_card.build_request_id`)
unique index `UX_status_one_card_per_company (cycle_id, source_key, routing_value)` (filtered: source_key/routing_value ไม่ NULL) บังคับ 1 บริษัท = 1 การ์ด/รอบ
การ์ดที่ resend/resubmit ใช้แถวเดิม เพิ่ม `card_version`

| คอลัมน์ | ชนิด | ความหมาย |
|---|---|---|
| `cycle_id` | NVARCHAR(64) CS_AS | รอบ `YYYY-MM` (PK) |
| `request_id` | NVARCHAR(128) CS_AS | รหัสการ์ด (PK) |
| `source_system` | NVARCHAR(16) | `NON_SAP` / `SAP` (CHECK) ประทับตอนส่งการ์ด ใช้เลือกตารางปลายทางตอน merge |
| `status` | NVARCHAR(32) | `PENDING` / `APPROVED` / `REJECTED` / `EXPIRED` (CHECK `CK_approval_status_status`; flow cancel ถูกถอดแล้ว) |
| `card_version` | INT (>=1) | เวอร์ชันการ์ด resend/resubmit = +1 (การ์ดเก่าตอบแล้วได้ STALE_CARD) |
| `event_id` | NVARCHAR(128) | event_id ของการ์ดที่ส่งครั้งล่าสุด ของ **ผู้รับคนแรกที่ Power Automate รับการ์ดจริง** (ถ้าส่งถึง owner ไม่สำเร็จแต่ถึง admin จะเป็นของ admin; `--no-send` = คนแรกในรายชื่อ) ผู้รับแต่ละคนมี event_id ของตัวเองใน payload แต่ตารางนี้เก็บแค่คนเดียว |
| `notified_at` | DATETIME2(3) | ส่งการ์ดเมื่อไหร่ |
| `expires_at` | DATETIME2(3) | การ์ดหมดอายุเมื่อไหร่ (ส่ง + 24 ชม.) |
| `responded_at` | DATETIME2(3) | เวลาที่ผู้ใช้กด (scan_unified ใช้เป็น cutoff) |
| `responded_by` | NVARCHAR(256) | อีเมลคนกดจริง (NULL = ยังไม่มีใครกด) |
| `record_count` | BIGINT (>=0) | จำนวนแถวในภาพ snapshot ที่การ์ดครอบ |
| `target_table` | NVARCHAR(256) | ตารางปลายทาง (`dbo.non_sap_target` / `dbo.sap_target`) |
| `source_key` | NVARCHAR(128) CS_AS | source ของการ์ด (ส่งเข้า merge) |
| `routing_value` | NVARCHAR(256) CS_AS | รหัสบริษัท (ส่งเข้า merge) |
| `source_table` | NVARCHAR(256) | ตาราง/view ต้นทาง (จาก registry) |
| `resend_count` | INT | resend/resubmit กี่ครั้ง (default 0) |
| `escalated_at` | DATETIME2(3) | (legacy) escalate ให้ admin เมื่อไหร่ ยังอยู่ใน schema แต่ไม่มี job ตั้งเวลาเขียนแล้ว (escalate เลิกใช้) |
| `responder_role` | NVARCHAR(16) | `OWNER` / `ADMIN` ใครกดจริง (CHECK; NULL = ยังไม่มีใครกด) ถูกล้างเป็น NULL ทุกครั้งที่ resend/resubmit (ใครกดเก็บใน `approval_log`) |
| `waiting` | NVARCHAR(256) | การ์ด PENDING รอใคร: เป็น UPN ของ data owner เสมอ (admin เป็นผู้กดสำรอง) snapshot ตอนส่ง ไม่ตามการแก้ routing_rule ทีหลัง; NULL เมื่อ APPROVED/REJECTED/EXPIRED |
| `action` | NVARCHAR(16) | เหตุการณ์ล่าสุด (CHECK) ดูตารางด้านล่าง |
| `sent_to` | NVARCHAR(32) NULL | ผู้รับที่ Power Automate รับการ์ดใบล่าสุดจริง: `OWNER,ADMIN` / `OWNER` / `ADMIN` (CHECK `CK_approval_status_sent_to`; NULL = ไม่ได้ส่ง เช่น `send_card --no-send`). ตั้งตอนส่งครั้งแรกและทุก resend/resubmit (`register_send`). ถ้าถึงเฉพาะ admin แถวยังเป็น `PENDING` แต่ `sent_to='ADMIN'` (`send_card` พิมพ์ `[WARN] การ์ดถึงเฉพาะ ADMIN ไม่ถึง OWNER`) migration: `sql/migrate_status_sent_to_older_cycle.sql` |
| `updated_at` | DATETIME2(3) | แก้ล่าสุด (default ICT; แอปต้อง set เองตอน UPDATE) |
| `loaded_at` | DATETIME2(3) | โหลดเข้า target เมื่อไหร่ (scan_unified เขียนเมื่อ `load_status=LOADED`) |
| `load_status` | NVARCHAR(32) | `LOADED` / `FAILED` / `SKIPPED_EMPTY_SOURCE` / `SUPERSEDED` / `SKIPPED_OLDER_CYCLE` (CHECK `CK_approval_status_load_status`; NULL = ยังไม่ถูก scan). `SKIPPED_OLDER_CYCLE` = การ์ด APPROVED ของรอบเก่าที่มารอบใหม่โหลดไปแล้ว (merge `REJECTED_OLDER_CYCLE`) เป็นสถานะสุดท้าย ไม่นับ fail ไม่ถูกหยิบซ้ำ |
| `company_name` | NVARCHAR(256) | ชื่อบริษัท คัดลอกจาก routing_rule ตอนส่งการ์ด |

Index: `IX_status_pending_expiry (expires_at) WHERE status='PENDING'` (expire_and_resend), `IX_status_loadable (status, responded_at)` (scan_unified)

**`status` กับ `action`**

| status | action | เกิดตอนไหน |
|---|---|---|
| PENDING | `SENT` | ส่งการ์ดครั้งแรก (`register_send` INSERT) |
| PENDING | `RESEND` | ส่งซ้ำ: resend หลังหมดอายุ, manual resend, `resubmit_card` (escalate เดิมแยกด้วย `escalated_at IS NOT NULL`) |
| EXPIRED | `EXPIRED` | หมดอายุ (`mark_expired`) |
| APPROVED / REJECTED | `RESPONDED` | มีคนกด (`mark_decision`) |

**การเปลี่ยนสถานะ:** ทุก transition ใช้ conditional UPDATE + เช็ค rowcount
`mark_decision` สำเร็จเฉพาะเมื่อ `status='PENDING'` และ `card_version` ตรง และยังไม่หมดอายุ ณ ตอนเขียน
การ์ด PENDING หมดอายุ -> `EXPIRED` แล้ว `expire_and_resend` ส่งใหม่ (`card_version+1`) จนกว่าจะพ้นวันที่ 1 ของเดือนถัดจากรอบ (หลังนั้น PENDING ที่หมดอายุค้าง EXPIRED = LAPSED ไม่ส่งซ้ำ)
การ์ด `REJECTED` / `EXPIRED` (รวม LAPSED) ส่งใหม่ได้ด้วย `src/resubmit_card.py` (ผู้ดูแลสั่งมือ) -> `PENDING` `card_version+1`
`escalate_to_admin` **เลิกใช้ (legacy)**: ส่งการ์ดเฉพาะ admin (`card_version+1`) ทำให้การ์ด owner เป็น `STALE_CARD` ไม่มี job ตั้งเวลาเรียกแล้ว (การ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว)

**ผู้รับการ์ด:** การ์ดปกติ (ส่งครั้งแรก/resend) ส่งถึง owner และ admin พร้อมกัน (admin ว่างก็ส่ง owner คนเดียว) แต่ละผู้รับมี event_id ของตัวเอง ใครกดก่อนชนะ ผู้กดทีหลังได้ `REJECTED_STAMP / NOT_PENDING`

คอลัมน์ที่ถอดออกจากตารางนี้แล้ว (ไม่มีใน `schema.sql` ปัจจุบัน): `cancel_*`, `reject_reason`, `row_ver`, `applied_scd2_keys` (`migrate_drop_cancel.sql`, `migrate_drop_reject_reason.sql`, `migrate_drop_row_ver.sql`, `migrate_drop_applied_scd2_keys.sql`), `comment`, `approval_type`, `load_batch_key` (batch key อยู่ที่ `load_batch_key` ของตารางปลายทาง)

## 2. `approval.approval_log` — idempotency + audit ของ callback
1 แถว = 1 `event_id` · PK `event_id`

| คอลัมน์ | ความหมาย |
|---|---|
| `event_id` | id ของ event (PK; ยิงซ้ำ = ไม่ประมวลซ้ำ) |
| `request_id` / `cycle_id` / `card_version` | trace กลับไปแถวใน approval_status |
| `decision` | `APPROVE` / `REJECT` (CHECK) |
| `responded_by` / `responded_at` | อีเมลคนกด + เวลากด (จาก callback) |
| `received_at` | callback เข้ามาเมื่อไหร่ (default ICT) |
| `source_key` / `routing_value` | scope |
| `processing_status` | `PROCESSING` / `COMPLETED` / `FAILED` / `IGNORED` (CHECK `CK_approval_log_proc_status`) |
| `processed_at` | ประมวลผลเสร็จเมื่อไหร่ |
| `error_type` | ถ้า `FAILED` = ชื่อ exception class; ถ้า `IGNORED` = เหตุผล (`NOT_PENDING` / `STALE_CARD` / `EXPIRED`); มิฉะนั้น NULL |
| `retry_count` | retry กี่ครั้ง (>=0) |
| `responder_role` | `OWNER` / `ADMIN` ของ event นี้ |
| `acted_on_behalf_of` | ถ้า ADMIN กด = UPN ของ owner ที่ถูกกดแทน (NULL ถ้า owner กดเอง) |

Index: `IX_log_cycle_request (cycle_id, request_id)`, `IX_log_received_at (received_at)` (anchor ของ retention, `sql/retention.sql`)

กติกา idempotency (`audit_store.claim`):
- event ใหม่ -> INSERT เป็น `PROCESSING`
- event เดิมที่เป็น `FAILED` -> retry ได้ (เพิ่ม `retry_count`)
- event เดิมที่เป็น `PROCESSING` -> ซ้ำ (ได้ `DUPLICATE_IGNORED`) ยกเว้น `PROCESSING` ที่ค้างเกิน 300 วินาที retry รับช่วงต่อได้ (เพิ่ม `retry_count`)
- event เดิมที่เป็น `COMPLETED` / `IGNORED` -> `DUPLICATE_IGNORED`

ผลลัพธ์ของ callback (`POST /approval/callback`) กับ `processing_status`

| ผลลัพธ์ | เหตุผล | `processing_status` ที่บันทึก |
|---|---|---|
| `COMPLETED` | stamp สำเร็จ (decision `APPROVED`/`REJECTED`, `responder_role` OWNER/ADMIN) | `COMPLETED` |
| `REJECTED_STAMP` | `NOT_PENDING` / `STALE_CARD` / `EXPIRED` | `IGNORED` (เหตุผลที่ `error_type`) |
| `UNAUTHORIZED_RESPONDER` | `UNKNOWN_REQUEST` / `NO_ROUTING_CONFIG` / `NOT_OWNER_OR_ADMIN` | ไม่เขียน `approval_log` (ตรวจสิทธิ์ก่อน claim) |
| `DUPLICATE_IGNORED` | event_id ซ้ำ (claim ไม่ผ่าน) | ไม่เขียนแถวใหม่ |
| HTTP 400 | event_id เดิมแต่ request/decision/responded_by ต่างจากที่บันทึก (collision) | ไม่แก้แถวเดิม |
| HTTP 500 | stamp/complete ล้ม | `FAILED` (`error_type` = ชื่อ exception) PA retry ได้ |

สิทธิ์: owner และ admin กดได้เสมอ (ไม่ผูกกับ `escalated_at`) ตรวจด้วย Entra object id; ถ้า config ไม่มี object id ใช้ UPN เฉพาะเมื่อ `CALLBACK_ALLOW_UPN_FALLBACK=1` admin ที่กด = `responder_role='ADMIN'`, `acted_on_behalf_of` = UPN ของ owner

## 3. `approval.scan_load_log` — log ของ merge / closure / snapshot
1 แถว = 1 การทำงาน (merge 1 คู่ source+company, closure 1 คู่ หรือ snapshot 1 ระบบ) · PK `log_id` (IDENTITY)

| คอลัมน์ | ความหมาย |
|---|---|
| `log_id` | PK |
| `run_id` | `unified:<cycle>` (merge/closure) หรือ `snapshot:<cycle>` |
| `cycle_id` | รอบ |
| `request_id` | request ของการ์ด (merge) หรือชื่อตาราง snapshot (แถว SNAPSHOT*) |
| `company_code` / `source_key` | คู่ที่ทำ (CS_AS) NULL สำหรับแถว SNAPSHOT* |
| `result` | ดูตารางด้านล่าง |
| `source_count` | จำนวนแถวใน snapshot ที่ merge |
| `active_before` | จำนวน ACTIVE ใน target ก่อน merge (แถว SNAPSHOT = จำนวน `is_active=1` ใน target) |
| `inserted_count` | จำนวนเวอร์ชันที่ insert (แถวใหม่ + เวอร์ชันใหม่ของแถวที่เปลี่ยน/กลับมา) (แถว SNAPSHOT = จำนวนแถวที่คัดลอก) |
| `updated_count` | จำนวนเวอร์ชันเก่าที่ถูกปิดเพราะ `row_hash` เปลี่ยน (หรือ key ที่เคย DELETED กลับมา) |
| `deleted_count` | จำนวนแถวที่มาร์ค DELETED (delete detection หรือ closure) |
| `nochange_count` | `max(source_count - inserted_count, 0)` |
| `dry_run` | 0 เสมอจาก flow ปัจจุบัน (merge dry-run ไม่เขียน log) view/guard ยัง filter ด้วยคอลัมน์นี้ |
| `post_snapshot` | merge นี้เกิดหลังที่ snapshot รายเดือนของรอบถูกสร้างแล้ว |
| `error_message` | รายละเอียด error / `FORCED` / `blocked=...` / `count_mismatch ...` |
| `source_as_of` | MAX(`_load_at`) ของ snapshot ที่ merge |
| `started_at` / `finished_at` | เวลาเริ่ม/จบ (default ICT) |

Index: `IX_scan_load_log_cycle (cycle_id, finished_at)`, `IX_scan_load_log_run (run_id)`, `IX_scan_load_log_src_comp (source_key, company_code, log_id)`, `IX_scan_load_log_finished_at (finished_at)`

**ค่า `result`** (CHECK `CK_scan_load_log_result` = ค่าในตาราง หรือ `LIKE 'FAILED[_]%'`)

| result | ความหมาย | เขียน `ops.source_load_status` |
|---|---|---|
| `LOADED` | merge สำเร็จ | upsert ทั้งแถว |
| `SKIPPED_EMPTY_SOURCE` | snapshot ว่าง (header.row_count=0) ไม่แตะ target | upsert ทั้งแถว |
| `CLOSED` | closure: ACTIVE ทั้งบริษัทกลายเป็น DELETED | upsert ทั้งแถว |
| `REJECTED_OLDER_CYCLE` | cycle < `last_cycle_id` (ตั้ง `approval_status.load_status = SKIPPED_OLDER_CYCLE` ไม่นับ fail) | ไม่เขียน |
| `NO_CONFIG` | ไม่มี registry/routing_rule ที่ active หรือ snapshot/target ไม่ตรงคอลัมน์ | ไม่เขียน |
| `FAILED_LOCK` | ขอ applock ไม่ได้ | `last_result` + `last_attempt_at` |
| `FAILED_NO_SNAPSHOT` | ไม่มี header ของ card_version ที่อนุมัติ | เหมือนข้างบน |
| `FAILED_SNAPSHOT_INCOMPLETE` | จำนวนแถวจริง != header.row_count | เหมือนข้างบน |
| `FAILED_DQ` | key เป็น NULL หรือ business_key ซ้ำใน snapshot | เหมือนข้างบน |
| `FAILED_DELETE_THRESHOLD` | จำนวนที่จะ DELETED เกินเกณฑ์ | เหมือนข้างบน |
| `FAILED_EXCEPTION` | exception ที่ไม่คาด (rollback แล้วเขียน log แยก) | UPDATE เฉพาะแถวที่มีอยู่แล้ว (ไม่ INSERT แถวใหม่) |
| `SNAPSHOT` / `SNAPSHOT_SKIPPED` / `SNAPSHOT_BLOCKED` / `SNAPSHOT_FAILED` | ผลของ `snapshot_unified` | ไม่เขียน |

`BAD_CONFIG`, `DRY_RUN` (migrate_scan_load_log_result_drop_badcfg_dryrun.sql) และ `SUPERSEDED`/`CANCELLED`/`NOT_LATEST_BATCH` (migrate_scan_load_log_result_cleanup.sql) ถูกถอดจาก CHECK แล้ว คอลัมน์ `load_batch_key` ถูกถอดจากตารางนี้แล้ว

---

# กลุ่ม B — Config

## 4. `approval.source_registry` — ทะเบียน source
1 แถว = 1 source · PK `source_key` · แถวใหม่ถูกสร้างอัตโนมัติโดย sync (`source_registration.register`) หลังตรวจว่าคอลัมน์ของ view ตรงกับตาราง snapshot/target

| คอลัมน์ | ความหมาย |
|---|---|
| `source_key` | `NON_SAP_<NAME>` หรือ `SAP_<code>` (PK, CS_AS) |
| `source_system` | `NON_SAP` / `SAP` (CHECK) |
| `source_table` | ตาราง/view ต้นทาง (auto-register ตั้งเท่ากับ `src_view`) |
| `staging_table` | ไม่ได้ใช้ใน flow ปัจจุบัน (NULL) |
| `routing_col` | คอลัมน์บริษัท = `company_code` |
| `id_col` | คอลัมน์ business key ใน hr: `scg_employee_id` (non-SAP) / `personnel_number` (SAP) |
| `approval_type` | `HR` (auto-register) ไม่มีผลต่อ logic merge |
| `active` | เปิดใช้งาน (0 = sync ปฏิเสธบริษัทของ source นี้, merge คืน NO_CONFIG) |
| `updated_at` | แก้ล่าสุด |
| `src_view` | view ใน hr เช่น `hr.v_sap_0250` (อ่านตอน clone_on_send) |
| `expected_refresh_days` | SLA: ข้อมูลควรสดทุกกี่วัน (default 30) |
| `grace_days` | ผ่อนผัน SLA (default 0) |
| `delete_threshold_pct` | เปอร์เซ็นต์ (เช่น 20.00) ของ guard ลบยกชุด; NULL (หรือ 0) = ใช้ `SCAN_DELETE_PCT` |
| `layout` | `WIDE` (ทุก source ที่ใช้งาน) หรือ `CANONICAL` (default ของคอลัมน์; legacy) CHECK `CK_reg_layout` |
| `status_col` | legacy (เพิ่มโดย `seed_source_hr.sql`, ใช้กับ HR_POSITION) |

`HR_POSITION` = source ทดสอบที่เลิกใช้ (`active=0`, layout CANONICAL, rule ปิดทั้งหมด)

## 5. `approval.routing_rule` — บริษัท -> ผู้อนุมัติ
1 แถว = 1 (source_key, routing_value) ในทางปฏิบัติ = 1 บริษัท · PK `(source_key, routing_value)` · FK -> source_registry · แถวถูกเขียนโดย `sync_routing_from_sharepoint.py` เท่านั้น

| คอลัมน์ | ความหมาย |
|---|---|
| `source_key` | source (FK) |
| `routing_value` | รหัสบริษัท (CS_AS) |
| `approver_upn` | อีเมล data owner |
| `approver_object_id` | Entra object id ของ owner (callback ใช้ยืนยัน; UPN เป็น fallback เมื่อ `CALLBACK_ALLOW_UPN_FALLBACK=1`) |
| `admin_upn` | อีเมล admin (NULL = ไม่มี admin: ส่งการ์ดแค่ owner) |
| `admin_object_id` | Entra object id ของ admin |
| `target_table` | `dbo.non_sap_target` / `dbo.sap_target` (ตั้งตาม System) |
| `active` | เปิดใช้งาน (ตรงกับ Active ใน SharePoint List) |
| `updated_at` | แก้ล่าสุด |
| `closed_from_cycle` | CHAR(7) `YYYY-MM` NULL ได้ (CHECK format+เดือน 01-12) บริษัทปิดตั้งแต่รอบนี้ ไม่มีช่องใน List ต้องตั้งด้วย SQL (ดู `docs/wide_layout.md` ข้อ 11) |
| `company_name` / `company_short_name` | ชื่อบริษัท (จาก List) |
| `source_system` | `NON_SAP` / `SAP` ของบริษัท (CHECK, NULL = ใช้ของ registry) merge/snapshot ใช้ `COALESCE(routing_rule.source_system, source_registry.source_system)` |

กฎจาก sync: เปลี่ยน System หลังตั้งแล้วไม่ได้; แถวที่ validate ไม่ผ่านไม่แตะตารางนี้ ประวัติทุกการเพิ่ม/แก้/ปิดอยู่ใน `routing_rule_history`

## 6. `approval.routing_rule_history` — ประวัติ owner/admin (append-only)
PK `history_id` (IDENTITY) · index `IX_rrh_scope (source_key, routing_value, synced_at DESC)`

| คอลัมน์ | ความหมาย |
|---|---|
| `source_key` / `routing_value` | บริษัท |
| `change_type` | `INSERT` / `UPDATE` / `DEACTIVATE` (CHECK) |
| `old_approver_upn` / `new_approver_upn` | owner ก่อน/หลัง |
| `old_admin_upn` / `new_admin_upn` | admin ก่อน/หลัง |
| `old_active` / `new_active` | active ก่อน/หลัง |
| `changed_by` | "Modified By" ของแถวใน SharePoint List (หรือ `sync:deactivate-missing`) |
| `sp_item_id` | id ของแถวใน List |
| `synced_at` | เวลาที่ sync เขียน |

---

# กลุ่ม C — ข้อมูลรวม (WIDE)

## 7. `approval.approval_snapshot_header` — หัวของภาพตอนส่งการ์ด
1 แถว = 1 การ์ด (scope = cycle + source + company + card_version) · PK `snapshot_header_id` · UNIQUE `UQ_snaph_scope (cycle_id, source_key, company_code, card_version)`
ใช้ร่วมกันทั้ง non-SAP และ SAP และ legacy

| คอลัมน์ | ความหมาย |
|---|---|
| `snapshot_header_id` | PK (IDENTITY) |
| `cycle_id` | CHAR(7) `YYYY-MM` (CHECK) |
| `source_key` / `company_code` / `request_id` | scope (CS_AS) |
| `card_version` | เวอร์ชันการ์ด (>=1) |
| `row_count` | จำนวนแถวในภาพ (>=0) 0 = ว่างจริง; ไม่มี header = ไม่เคย clone |
| `captured_at` | เวลา clone (anchor ของ retention) |

UNIQUE ทำให้ clone ซ้ำของ scope เดิมเป็น no-op (ได้ภาพเดิม)

## 8. `approval.approval_snapshot_non_sap` / `approval.approval_snapshot_sap` — ภาพที่ผู้อนุมัติเห็น
1 แถว = 1 employee ในภาพ · PK `snapshot_id` · FK `snapshot_header_id` -> header · UNIQUE `(snapshot_header_id, business_key)`
สร้างโดย `sql/wide_non_sap.sql` / `sql/wide_sap.sql`

| ส่วน | คอลัมน์ |
|---|---|
| control (8) | `snapshot_id`, `snapshot_header_id`, `cycle_id`, `source_key`, `company_code`, `card_version`, `business_key` (= `LTRIM(RTRIM(id_col))`), `source_as_of` (= `_load_at` ของแถวใน hr) |
| data | คอลัมน์ของ hr ยกเว้น `company_code`, `_log_id`, `_load_at` ชื่อ/ชนิดเดียวกับ hr (`NVARCHAR(4000)` และ `DATE`) |
| รวม | non-SAP 77 คอลัมน์ (8+69), SAP 320 คอลัมน์ (8+312) |

- clone_on_send คัดลอกทั้งบริษัท ใน transaction เดียวใต้ SNAPSHOT isolation
- ตรวจก่อน clone ว่า view ใน hr ตรงกับตาราง snapshot ถ้า hr เพิ่ม/ลบคอลัมน์ ระบบหยุดและแจ้ง (ดู `docs/wide_layout.md` ข้อ 6)
- merge อ่านจากตารางนี้ (card_version ที่ APPROVED) ไม่อ่าน hr สด

## 9. `dbo.non_sap_target` / `dbo.sap_target` — ตารางรวมปลายทาง (SCD type 2)
1 แถว = 1 เวอร์ชันของ 1 employee · PK `row_sk` (IDENTITY, id ใหม่ทุกเวอร์ชัน)
ทุก source ของระบบเดียวกันรวมในตารางเดียว แยกกันด้วย `source_key` (FK -> `source_registry`)

| กลุ่ม | คอลัมน์ | ความหมาย |
|---|---|---|
| key | `source_key`, `company_code`, `business_key` | scope + รหัส employee (`business_key` = ค่า `id_col`) NVARCHAR 128/64/128 CS_AS |
| data | คอลัมน์ของ hr ยกเว้น `company_code`, `_log_id`, `_load_at` | non-SAP 69 คอลัมน์, SAP 312 คอลัมน์ (ชนิดเดียวกับ snapshot) |
| version | `row_hash` | VARBINARY(32) SHA2_256 ของคอลัมน์ data ทั้งหมด |
| | `valid_from` / `valid_to` | DATETIME2(3) เริ่ม/ปิดเวอร์ชัน (active = `valid_to` NULL) |
| | `is_active` | 1 = เวอร์ชันปัจจุบัน (รวมแถว DELETED marker) |
| | `row_state` | `ACTIVE` / `DELETED` (CHECK) |
| lineage | `source_system` | default `NON_SAP` / `SAP` |
| | `cycle_id` | CHAR(7) CHECK `YYYY-MM` |
| | `request_id`, `load_batch_key` | request ของการ์ด และ `cycle:source:company` |
| | `loaded_at`, `source_as_of`, `deleted_at` | เวลาโหลด, `_load_at` ของ hr, เวลามาร์ค DELETED |

นับคอลัมน์: non-SAP 85 (3 key + 69 data + 13 control), SAP 328 (3 + 312 + 13)
Index: `UQ_non_sap_target_active` / `UQ_sap_target_active` UNIQUE `(source_key, company_code, business_key) WHERE is_active=1` (1 employee มีเวอร์ชัน active ได้แถวเดียว), `IX_non_sap_target_scope` / `IX_sap_target_scope` `(source_key, company_code, is_active) INCLUDE (business_key, row_state, row_hash)`
ชื่อตารางที่โค้ดใช้กำหนดที่เดียวใน `src/wide_layout.py` (`TABLES`)

**row_hash:** คำนวณจากคอลัมน์ data ทั้งหมดตามลำดับคอลัมน์ ตัวคั่น `NCHAR(31)` NULL เป็น `<NULL>` แบ่งเป็นก้อนละ 100 คอลัมน์ (เพราะ `CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์) แต่ละก้อนขึ้นต้นด้วย `CONVERT(NVARCHAR(MAX), N'')` กันการตัดที่ 4000 ตัวอักษร ไม่รวม key, lineage, `source_as_of`

**ความหมายของแถว (SCD2):**

| สถานการณ์ | ผลในตาราง |
|---|---|
| employee ใหม่ | insert แถว `ACTIVE`, `is_active=1` |
| ข้อมูลเปลี่ยน (`row_hash` ต่าง) | ปิดเวอร์ชันเดิม (`is_active=0`, `valid_to`) + insert เวอร์ชันใหม่ |
| หายจาก snapshot | ปิดเวอร์ชันเดิม + insert แถว `DELETED` (`is_active=1`, `deleted_at`) ไม่ลบจริง |
| กลับมาอีกใน snapshot | ปิดแถว `DELETED` + insert เวอร์ชัน `ACTIVE` ใหม่ |
| closure (บริษัทปิด) | ACTIVE ทุกแถวของ (source, company) -> ปิด + insert `DELETED` (ข้าม delete threshold) |

รายละเอียดกฎ merge: `docs/design_unified_target.md`

## 10. `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>` — snapshot รายเดือน
สร้างโดย `src/snapshot_unified.py` (ชื่อ `ts.snapshot_name(cycle, system)` เช่น `NON_SAP_202701`, schema ตาม `SNAPSHOT_SCHEMA` default `dbo`)
- เนื้อหา = ทุกแถว `is_active=1` ของตารางปลายทางระบบนั้น (ทุก source ทุกบริษัท) **รวมแถว `DELETED`** ที่ยัง `is_active=1`
- คอลัมน์ = คอลัมน์ทั้งหมดของตารางปลายทางยกเว้น `row_sk` + `snapshot_cycle` (NVARCHAR(16)) + `snapshot_taken_at` (DATETIME2(3)) -> non-SAP 86, SAP 329
- PK `(source_key, company_code, business_key)`
- สร้างด้วย `SELECT INTO` ใต้ SNAPSHOT isolation เป็น `<name>__tmp` -> ADD PK -> `sp_rename` swap (atomic)
- มีอยู่แล้ว -> `SNAPSHOT_SKIPPED` เว้นแต่ `--overwrite`
- guard ต่อ (source, company) ก่อนสร้าง (ดูหัวข้อ "Snapshot รายเดือน")

ไม่ใช่ตัวเดียวกับ `approval_snapshot_*` (ข้อ 8): ตารางนี้ = ภาพ target หลัง merge ไว้ตรวจย้อนหลัง; ข้อ 8 = ภาพ hr ตอนส่งการ์ด

## 11. กลุ่ม ops

### `ops.source_load_status` — สถานะล่าสุดต่อ (source, company)
PK `(source_key, company_code)` เก็บค่าล่าสุดเท่านั้น (ประวัติอยู่ใน `scan_load_log`)

| คอลัมน์ | ความหมาย |
|---|---|
| `last_cycle_id` | รอบล่าสุดที่เขียนสำเร็จ (ไม่ถอยหลัง; CHECK format) |
| `last_result` | `LOADED` / `SKIPPED_EMPTY_SOURCE` / `CLOSED` / `FAILED_*` |
| `last_loaded_at` | โหลดสำเร็จล่าสุดเมื่อไหร่ |
| `last_attempt_at` | พยายามล่าสุด (รวมที่ล้ม) |
| `source_as_of` | MAX(`_load_at`) ของ snapshot ที่โหลดล่าสุด (NULL เมื่อ CLOSED) |
| `active_rows` | จำนวนแถว `ACTIVE` ของ (source, company) ใน target |

ผลล้มแบบ `FAILED_*` เขียนเฉพาะ `last_result` + `last_attempt_at` (ไม่แตะ `last_loaded_at`, `source_as_of`, `active_rows`, `last_cycle_id`) `REJECTED_OLDER_CYCLE` และ `NO_CONFIG` ไม่เขียนตารางนี้

### `ops.v_source_freshness` — flag ต่อ (source, company)
แถวมาจาก `routing_rule` ที่ `active=1` join `source_registry` ที่ `active=1` (ไม่กรองระบบ: **ครอบคลุมทั้ง NON_SAP และ SAP**) left join `source_load_status`
คอลัมน์: `source_key`, `company_code`, `source_system` (= `COALESCE(routing_rule.source_system, source_registry.source_system)`; migration `sql/migrate_freshness_all_systems.sql`), `expected_refresh_days`, `grace_days`, `last_cycle_id`, `last_result`, `last_loaded_at`, `source_as_of`, `active_rows`, `days_since_fresh`, `freshness_flag`

| `freshness_flag` | เงื่อนไข (เช็กตามลำดับ) |
|---|---|
| `NEVER_LOADED` | ไม่มีแถวใน source_load_status |
| `CLOSED` | `last_result = 'CLOSED'` |
| `FAILING` | `last_result` ไม่ใช่ LOADED / SKIPPED_EMPTY_SOURCE / CLOSED |
| `STALE` | `days_since_fresh > expected_refresh_days + grace_days` (นับจาก `COALESCE(source_as_of, last_loaded_at)` ถึงเวลาไทยปัจจุบัน) |
| `OK` | อื่นๆ |

### `ops.v_source_sla_history` — ประวัติโหลดรายรอบ
จาก `scan_load_log` เฉพาะ `result NOT LIKE 'SNAPSHOT%'`, `dry_run=0`, `source_key IS NOT NULL`
คอลัมน์: `source_key`, `company_code`, `cycle_id`, `result`, `source_as_of`, `finished_at`, `expected_refresh_days`, `days_over_sla = DATEDIFF(DAY, <วันแรกของ cycle>, finished_at) - expected_refresh_days` (บวก = ช้ากว่ากำหนด)

### `ops.v_approved_latest_per_company` / `_cycle` (`sql/ops_dashboard.sql`)
เฉพาะการ์ด `APPROVED` ล่าสุดต่อ (source_key, company) ข้ามทุกรอบ / ต่อ (source_key, company, cycle) เรียงด้วย `updated_at` แล้ว `request_id` คอลัมน์: `cycle_id`, `source_key`, `company_code`, `request_id`, `status`, `card_version`, `responded_by`, `responded_at`, `load_status`, `loaded_at`, `updated_at`

---

# หลักการทำงาน

## Snapshot ตอนส่งการ์ด (`snapshot_source.clone_on_send`)
ป้องกัน hr เปลี่ยนระหว่างรออนุมัติ: ถ่ายสำเนา hr view ของ (source, company) ทั้งหมด ณ เวลาส่งการ์ด แล้วทุกอย่างยึดสำเนานั้น
1. `clone_on_send`: ตรวจ view ตรงกับตาราง snapshot -> INSERT header + rows ใน transaction เดียว (SNAPSHOT isolation) idempotent ต่อ (cycle, source, company, card_version)
2. ยอดบนการ์ดและไฟล์ Excel (ปุ่ม View) อ่านจาก snapshot
3. ส่งการ์ด -> `register_send` เขียน PENDING
4. Reject/หมดอายุ: ไม่แตะ target (snapshot ค้างเป็นหลักฐาน ลบตาม retention)

ถ่ายภาพเต็มทั้งบริษัท (ไม่ใช่แค่แถวที่เปลี่ยน) เพราะ delete detection ต้องเห็นชุดเต็ม
header แยก "ว่างจริง" (`row_count=0`) ออกจาก "ไม่มีภาพ" (ไม่มี header)

## Merge (`unified_load.merge_one`)
merge 1 (source, company, cycle, card_version) ใน transaction เดียว อ่านจาก snapshot ของ `card_version` ที่ APPROVED ลำดับ:

| # | ขั้น | ผลถ้าไม่ผ่าน |
|---|---|---|
| 1 | registry ของ source ต้อง `active=1` และมี routing_rule ที่ `active=1` | `NO_CONFIG` |
| 2 | (WIDE) snapshot กับ target ต้องมีคอลัมน์ data ตรงกัน | `NO_CONFIG` (ข้อความบอกคอลัมน์ที่ต่าง) |
| 3 | applock ต่อ (source, company) รอ 10 วินาที | `FAILED_LOCK` |
| 4 | cycle guard: `cycle < last_cycle_id` (ข้ามเมื่อเป็น closure) | `REJECTED_OLDER_CYCLE` |
| 5 | header ของ card_version ต้องมี | `FAILED_NO_SNAPSHOT` |
| 6 | จำนวนแถวใน snapshot ต้องเท่ากับ `header.row_count` | `FAILED_SNAPSHOT_INCOMPLETE` |
| 7 | DQ: key เป็น NULL หรือ `business_key` ซ้ำ | `FAILED_DQ` |
| 8 | snapshot ว่าง | `SKIPPED_EMPTY_SOURCE` (target ไม่ถูกแตะ; เขียน status + log) |
| 9 | delete threshold | `FAILED_DELETE_THRESHOLD` |
| 10 | 3 steps SCD2: close changed -> insert new -> delete detect (ทุกคำสั่ง scope `source_key` + `company_code`) | |
| 11 | upsert `ops.source_load_status` + insert `scan_load_log` (`LOADED`) แล้ว commit | |

เมื่อ rollback ที่ขั้น 1-9 ระบบเขียน log (autocommit) หลัง rollback; ผลที่ขึ้นต้น `FAILED` เขียน `source_load_status` ด้วย
delete threshold: นับแถว ACTIVE ที่จะถูกมาร์ค DELETED; ล้มเมื่อ `จำนวน > 10 (SCAN_DELETE_MIN)` และ `จำนวน > pct x ACTIVE ก่อน merge` โดย pct = `source_registry.delete_threshold_pct / 100` ถ้ามีค่า มิฉะนั้น `SCAN_DELETE_PCT` (default 0.20)
`post_snapshot` = มีตาราง `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` ของรอบนั้นอยู่แล้วตอน merge (merge ทำต่อได้ แค่ติด flag)
closure ใช้ `merge_one(is_closing_run=True)`: ไม่อ่าน snapshot, ข้าม cycle guard และ delete threshold, ผล `CLOSED`

## scan_unified (วันที่ 1, `src/scan_unified.py --cycle YYYY-MM`)
1. เลือกการ์ด `APPROVED` ของ cycle ที่ `responded_at` ไม่ NULL และ `< cutoff` (default = ตอนนี้) และ `load_status` ไม่ใช่ `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE` (ที่เป็น `FAILED` หรือ `SKIPPED_EMPTY_SOURCE` จะถูกหยิบใหม่เมื่อรันซ้ำ)
2. ต่อ (source, company) เลือกใบที่ `responded_at` ล่าสุด (tie-break `card_version`) ใบอื่น -> `SUPERSEDED` (ปกติไม่เกิดเพราะ unique index 1 การ์ด/บริษัท/รอบ)
3. `merge_one` ต่อใบ แล้วตั้ง `approval_status.load_status`: `LOADED`, `SKIPPED_EMPTY_SOURCE`, `SKIPPED_OLDER_CYCLE` (จาก `REJECTED_OLDER_CYCLE`: สถานะสุดท้าย ไม่นับ fail ไม่ถูกหยิบซ้ำ) หรือ `FAILED` (ผลอื่นทั้งหมด รวม `NO_CONFIG` และ `FAILED_*` ตั้ง `FAILED` และนับว่ามี fail)
4. `run_closures`: คู่ที่ rule `active=1`, `closed_from_cycle <= cycle`, และ `last_result` เป็น NULL หรือไม่ใช่ `CLOSED`
5. ไม่มี fail -> `snapshot_all`; มี fail -> ข้าม snapshot (ผลคืน `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` ไม่เขียน log)
exit code: 0 ปกติ, 1 มี merge/closure/snapshot fail, 2 snapshot ถูก BLOCKED

## Snapshot รายเดือน (`snapshot_unified.snapshot_all`)
ทำต่อระบบ (NON_SAP, SAP) แยกกัน SAP ทำเมื่อมี rule SAP active หรือ `dbo.sap_target` ยังมีแถว `is_active=1` (ไม่งั้น `SNAPSHOT_NOT_APPLICABLE`) NON_SAP ทำเสมอ
1. ถ้าระบบมี source ทั้ง WIDE และ CANONICAL ที่ active พร้อมกัน -> `SNAPSHOT_BLOCKED` (ไม่ข้ามเงียบ)
2. applock ต่อระบบ+รอบ
3. ตารางมีอยู่แล้วและไม่ `--overwrite` -> `SNAPSHOT_SKIPPED`
4. guard ต่อ (source, company) ของ rule ที่ active (ตัดคู่ที่ `closed_from_cycle < cycle` และ `CLOSED` แล้ว): ผล scan ล่าสุดของรอบ
   - A: ไม่มีผลเลย (หรือผลล่าสุดเป็นค่าอื่นนอกรายการ B/C; `REJECTED_OLDER_CYCLE` นับว่าครบ ไม่อยู่กลุ่ม A)
   - B: ล่าสุดเป็น `NO_CONFIG` หรือ `FAILED_*`
   - C: ล่าสุดเป็น `SKIPPED_EMPTY_SOURCE` แต่รอบก่อนหน้าล่าสุดเคย `LOADED`
   ไม่ผ่าน -> `SNAPSHOT_BLOCKED` เว้นแต่ `--force` (log `FORCED`) ข้อความกลุ่ม A แสดงสถานะการ์ดของแต่ละคู่ (`PENDING`/`REJECTED`/`EXPIRED`/`APPROVED`/`NO_CARD`) เช่น `SAP_0250/0250(REJECTED)` พร้อมแนะนำ `resubmit_card.py` แล้วรัน scan_unified ซ้ำ (ผล `run_guard()` มีคีย์ `group_a_card`)
5. copy `is_active=1` -> `__tmp` -> ADD PK -> swap -> log `SNAPSHOT` (ตรวจ count ตรงกับ target)
exit code: 0 OK/SKIPPED/NOT_APPLICABLE, 2 BLOCKED, 1 FAILED (FAILED ชนะ BLOCKED)

## Retention (`src/retention_purge.py`, รายวัน 04:00)
เก็บ 365 วัน (`RETENTION_DAYS`/`--days`, ขั้นต่ำ 30 มิฉะนั้นปฏิเสธ)
- `scan_load_log` (anchor `finished_at`) และ `approval_log` (anchor `received_at`) ลบเป็น batch
- `approval_snapshot_header` + rows (`approval_snapshot_non_sap`, `approval_snapshot_sap`, `approval_snapshot` legacy) ลบตามอายุ `captured_at` **และ** เฉพาะการ์ดที่จบ lifecycle: `status IN ('REJECTED','EXPIRED')` หรือ `APPROVED` + `load_status='LOADED'`
- ไม่ลบ `approval_status`, ตารางปลายทาง, snapshot รายเดือน

---

# ตารางที่ถอดแล้ว / legacy

## 12. Legacy: โครง CANONICAL 7 คอลัมน์ (CANONICAL, only used by old tests)
ไม่มี source ใช้งาน (`source_registry.layout='WIDE'` ทั้งหมด) โค้ดเส้นทางนี้ยังอยู่เพื่อให้เทสต์เดิมรันได้ (`tests/_run_all.py`)

| ตาราง | หมายเหตุ |
|---|---|
| `dbo.non_sap_target_old7`, `dbo.sap_target_old7` | ตารางรวมแบบเดิม: key + `record_name`, `record_status`, `effective_date`, `attributes_json` + คอลัมน์ควบคุมเดียวกับ WIDE (ชื่อกำหนดใน `src/target_systems.py`; DDL `sql/non_sap_target.sql`, `sql/sap_target.sql`) |
| `approval.approval_snapshot` | ภาพตอนส่งการ์ดแบบ 7 คอลัมน์ ผูก header เดียวกัน (`sql/approval_snapshot.sql`, UNIQUE `UQ_snap_bk`, index `IX_snap_pick`) retention ยังลบแถวนี้ |
| `dbo.ods_hr_position`, `dbo.ods_source_b`, `dbo.ods_source_c` | ตาราง ODS จำลอง (`sql/ods_sources.sql`) |
| `dbo.hr_position`, `dbo.hr_position_target` | source/target จำลองของ HR (`scan_load.py`, `snapshot.py`; ไม่ schedule แล้ว) |
| `approval.target_field_map` | map คอลัมน์ (สร้างโดย `schema.sql` ไม่มีโค้ด flow ใช้) |
| `HR_POSITION` ใน source_registry | `active=0`, rule ปิดทั้งหมด |

สูตร hash ของ legacy: `SHA2_256(record_name | record_status | effective_date | attributes_json)` คั่น `NCHAR(31)` (ฟังก์ชัน `_hash_expr` ใน `unified_load.py`)

## 13. ที่เอาออกแล้ว (อย่าอ้างในเทสต์)
- schema `src` และ view `src.v_<source_key>` (ไม่มีใน DB), canonical contract check ตอน merge
- `ops.merge_queue` (เป็นแค่ดีไซน์ ไม่เคยสร้าง)
- flow cancel / `cancel_approval.py` และคอลัมน์ `cancel_*`
- `approval_status.status` ค่า `NO_NOTIFICATION`, `CANCELLED*`

---

# วิธีดูข้อมูล

```sql
SELECT TOP 50 * FROM approval.scan_load_log WHERE result NOT LIKE 'SNAPSHOT%' ORDER BY log_id DESC;
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag;           -- NON_SAP + SAP (กรองด้วย source_system)
SELECT source_key, company_code, last_cycle_id, last_result, active_rows FROM ops.source_load_status;
SELECT source_key, COUNT(*) FROM dbo.non_sap_target WHERE is_active=1 AND row_state='ACTIVE' GROUP BY source_key;
SELECT * FROM approval.approval_status WHERE cycle_id = '2027-01';
SELECT processing_status, error_type, COUNT(*) FROM approval.approval_log GROUP BY processing_status, error_type;
```
