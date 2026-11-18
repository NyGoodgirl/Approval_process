# Schema Reference — team_approval_poc (Azure SQL)

อธิบายทุกตารางในระบบ: ใช้ทำอะไร, แต่ละคอลัมน์หมายถึงอะไร, และหลักการทำงาน
รวมถึงกลไก **merge** และ **snapshot** ของโซน unified

> schema จริงอยู่ที่ `sql/*.sql` · ดีไซน์ flow ที่ `docs/design_unified_target.md`,
> `docs/unified_operations_guide.md`, `docs/design_scan_load.md`

> ⚠️ **ปัจจุบัน source ใช้โครงสร้างแบบ WIDE** (ตารางปลายทางและ snapshot มีคอลัมน์เหมือน `hr` ตรงๆ) —
> อ่าน **`docs/wide_layout.md`** ก่อน ส่วนที่เขียนว่า "canonical 7 คอลัมน์ + `attributes_json`" ในเอกสารนี้
> (ข้อ 7, 11, 12, 14 และหัวข้อเหตุผลการออกแบบ) คือโครงสร้างเดิม (legacy) ซึ่งตอนนี้อยู่ในตาราง
> `dbo.non_sap_target_old7` / `dbo.sap_target_old7` และใช้เฉพาะ source ที่ `source_registry.layout = 'CANONICAL'`
> (ไม่มี source ใช้งานอยู่แล้ว เหลือไว้ให้เทสต์เดิม)

---

## ภาพรวม — ตารางแบ่งเป็น 3 กลุ่ม

```
กลุ่ม A: Approval (state machine การ์ด)        schema = approval
  approval_status   สถานะการ์ดอนุมัติ (ศูนย์กลาง)
  approval_log    audit ของ callback (idempotency)
  scan_load_log           log ทุกการ merge/closure/snapshot
  approval_snapshot_header  หัวของภาพ ODS ตอนส่งการ์ด (1 แถว/การ์ด, row_count)
  approval_snapshot         ★ สำเนา ODS ณ เวลาส่งการ์ด (ชุดที่ผู้อนุมัติเห็น + merge ใช้)

กลุ่ม B: Config (ทะเบียน source + routing)     schema = approval
  source_registry         1 แถว/source: ตารางไหน, view ไหน, SLA
  routing_rule            1 แถว/(source, company): approver, ปิดบริษัทรอบไหน
  target_field_map        map คอลัมน์ source->target (ยังไม่ใช้ใน POC)

กลุ่ม C: Unified data (ตารางรวม + freshness)
  dbo.non_sap_target      ★ ตารางรวมปลายทาง ทุก source (กันปนด้วย source_key)
  ops.source_load_status  freshness ล่าสุดต่อ (source, company)
  ops.v_source_freshness  VIEW แปลงสถานะเป็น flag
  ops.v_source_sla_history VIEW ประวัติโหลดช้า
  dbo.ods_<SOURCE>        ตาราง ODS canonical ต่อ source (ชี้ src_view ตรง — ไม่มี view แปลง)
  dbo.NON_SAP_<yyyyMM>    snapshot รายเดือน (freeze)

legacy (HR แยกตาราง — ไม่ schedule แล้ว):
  dbo.hr_position         source จำลอง HR
  dbo.hr_position_target  target เดิมของ HR (ก่อนรวมเข้า non_sap_target)
```

## ER diagram (ความสัมพันธ์ตาราง)

```mermaid
erDiagram
    source_registry ||--o{ routing_rule : "source_key (FK)"
    source_registry ||--|| ods_source : "src_view ชี้ตาราง ODS"
    source_registry ||--o{ non_sap_target : "source_key (FK)"
    routing_rule ||--o{ approval_status : "source_key+routing_value"
    approval_status ||--o{ approval_log : "cycle_id+request_id"
    approval_status ||--o{ scan_load_log : "cycle+source+company"
    approval_status ||--o{ approval_snapshot_header : "cycle+request+card_version"
    approval_snapshot_header ||--o{ approval_snapshot : "snapshot_header_id (FK)"
    ods_source ||--o{ approval_snapshot : "clone ตอนส่งการ์ด"
    approval_snapshot ||--o{ non_sap_target : "merge อ่านจาก snapshot"
    non_sap_target ||--o{ source_load_status : "source_key+company_code"
    non_sap_target ||--|| snapshot_NON_SAP : "freeze is_active=1"
    source_load_status ||--|| v_source_freshness : "แปลงเป็น flag"
    scan_load_log ||--|| v_source_sla_history : "ประวัติ SLA"

    source_registry {
        nvarchar source_key PK
        nvarchar src_view "ชี้ view canonical"
        int expected_refresh_days "SLA"
        decimal delete_threshold_pct "guard ลบยกชุด"
    }
    routing_rule {
        nvarchar source_key PK_FK
        nvarchar routing_value PK "company CS_AS"
        nvarchar approver_upn "data owner"
        nvarchar admin_upn "กดแทนเมื่อ escalate"
        char closed_from_cycle "บริษัทปิดรอบไหน"
    }
    approval_status {
        nvarchar cycle_id PK
        nvarchar request_id PK
        nvarchar status "APPROVED/PENDING/..."
        nvarchar source_key "scan ส่งเข้า merge"
        nvarchar routing_value "company"
        nvarchar load_status "LOADED/FAILED/SUPERSEDED"
        nvarchar waiting "PENDING: รอใครกด"
        nvarchar action "SENT/RESEND/EXPIRED/RESPONDED"
    }
    approval_log {
        nvarchar event_id PK "idempotency"
        nvarchar decision "APPROVE/REJECT"
    }
    non_sap_target {
        bigint row_sk PK
        nvarchar source_key "กันปน"
        nvarchar company_code
        nvarchar business_key
        nvarchar record_status "ดิบ"
        varbinary row_hash "ตรวจเปลี่ยน"
        bit is_active "1=ปัจจุบัน"
        nvarchar row_state "ACTIVE/DELETED/CANCELLED"
    }
    source_load_status {
        nvarchar source_key PK
        nvarchar company_code PK
        char last_cycle_id
        nvarchar last_result
        int active_rows
    }
    scan_load_log {
        bigint log_id PK
        nvarchar result "LOADED/CLOSED/SNAPSHOT..."
        bit post_snapshot
    }
    snapshot_NON_SAP {
        nvarchar source_key PK
        nvarchar company_code PK
        nvarchar business_key PK
        nvarchar snapshot_cycle
    }
    ods_source {
        nvarchar company_code "canonical 7 คอลัมน์ (ตาราง ODS)"
        nvarchar business_key
        nvarchar record_name
        nvarchar attributes_json
    }
    v_source_freshness {
        nvarchar freshness_flag "NEVER_LOADED/CLOSED/FAILING/STALE/OK"
    }
```

การไหลของข้อมูล (flow หลัก):
```
กด Approve → approval_status.status=APPROVED
   ↓ วันที่ 1: scan_unified
scan APPROVED → merge แต่ละ source → non_sap_target + source_load_status + scan_load_log
   ↓
snapshot → dbo.NON_SAP_<yyyyMM>
```

---

# กลุ่ม A — Approval

## 1. `approval.approval_status` — สถานะการ์ด (ศูนย์กลาง)
1 แถว = 1 การ์ดอนุมัติ · PK `(cycle_id, request_id)`
ทุก flow อ่าน/เขียนตารางนี้ เป็น state machine หลัก

| คอลัมน์ | ชนิด | ใช้ทำอะไร |
|---|---|---|
| `cycle_id` | NVARCHAR(64) CS_AS | รอบ เช่น `2027-01` (ส่วนหนึ่งของ PK) |
| `request_id` | NVARCHAR(128) CS_AS | รหัสคำขอ 1 ใบ/การ์ด (ส่วนหนึ่งของ PK) |
| `source_system` | NVARCHAR(16) | NON_SAP / SAP |
| `status` | NVARCHAR(32) | **สถานะการ์ด**: PENDING / APPROVED / REJECTED / EXPIRED (CHECK `CK_approval_status_status`) |
| `card_version` | INT | เวอร์ชันการ์ด — resend = +1 (การ์ดเก่ากลายเป็น STALE) |
| `event_id` | NVARCHAR(128) | id ของ event ส่งการ์ด |
| `notified_at` | DATETIME2 | ส่งการ์ดเมื่อไหร่ |
| `expires_at` | DATETIME2 | การ์ดหมดอายุเมื่อไหร่ (Flow 4 ใช้หา PENDING ที่หมดอายุ) |
| `responded_at` | DATETIME2 | **user กด Approve/Reject เมื่อไหร่** (scan ใช้เป็น cutoff) |
| `responded_by` | NVARCHAR(256) | **ใครกดจริง** (เขียนตอน callback เท่านั้น; null = ยังไม่มีใครกด) |
| `record_count` | BIGINT | จำนวน record ที่การ์ดนี้ครอบ |
| `target_table` | NVARCHAR(256) | ตารางปลายทาง |
| `source_key` | NVARCHAR(128) CS_AS | **source ของการ์ด** — scan ส่งเข้า merge |
| `routing_value` | NVARCHAR(256) CS_AS | **company** — scan ส่งเข้า merge |
| `source_table` | NVARCHAR(256) | ตาราง source |
| `resend_count` | INT | resend กี่ครั้ง (default 0; escalate ก็นับ) |
| `updated_at` | DATETIME2 | แก้ล่าสุด (default เวลาไทย ICT) |
| `loaded_at` | DATETIME2 | โหลดเข้า target เมื่อไหร่ |
| `load_status` | NVARCHAR(32) | **LOADED / FAILED / SKIPPED_EMPTY_SOURCE / SUPERSEDED** (scan เขียนหลัง merge — กัน scan ซ้ำ) |
| `escalated_at` | DATETIME2 | **ถูก escalate ให้ admin เมื่อไหร่** (null = ยังไม่ escalate; escalation job ใช้กันส่งซ้ำ) |
| `responder_role` | NVARCHAR(16) | **OWNER / ADMIN** — ใครเป็นคนกดจริง (null = ยังไม่มีใครกด) |
| `waiting` | NVARCHAR(256) | **การ์ด PENDING รอใครกด** — UPN ที่การ์ดใบล่าสุดส่งไปหา (owner ปกติ / admin ตอน escalate). snapshot ตอนส่ง ไม่วิ่งตาม routing_rule ที่แก้ทีหลัง; NULL เมื่อ APPROVED/REJECTED/EXPIRED (ดู `sql/migrate_waiting.sql`) |
| `action` | NVARCHAR(16) | **เหตุการณ์ล่าสุดของการ์ด** (CHECK `CK_approval_status_action`, ดู `sql/migrate_action.sql`) — ดูตารางด้านล่าง |

**`action` คู่กับ `status`:**

| status | action | เกิดตอนไหน |
|---|---|---|
| PENDING | `SENT` | ส่งการ์ดครั้งแรก (`register_send` INSERT) |
| PENDING | `RESEND` | ส่งซ้ำ: resend หลังหมดอายุ, manual resend, resubmit, **escalate** (แยก escalate ได้ด้วย `escalated_at IS NOT NULL`) |
| EXPIRED | `EXPIRED` | หมดอายุ (`mark_expired`) |
| APPROVED / REJECTED | `RESPONDED` | มีคนกด (`mark_decision`) |

> คอลัมน์ที่ถอดแล้ว (`sql/migrate_drop_comment_apptype_batchkey.sql`): `comment`, `approval_type`,
> `load_batch_key` — batch key ที่ใช้จริงอยู่ที่ `dbo.non_sap_target.load_batch_key`;
> ประเภทอนุมัติดูที่ `source_registry.approval_type`

**หลักการ:** transition สำคัญ (approve/expire ชนกัน) ใช้ **conditional UPDATE + เช็ค rowcount**
(ประทับได้เฉพาะถ้า "ยัง PENDING + card_version ตรง" ณ ตอนเขียน) กัน 2 เหตุการณ์ชนกัน

**admin escalation (owner ไม่ว่าง → ส่งให้ admin ก่อนวันที่ 1):**
`scan_unified` รัน "วันที่ 1" ดึงเฉพาะ APPROVED. ถ้า data owner ยังไม่กดใกล้ deadline
งานจะตกรอบ. job `src/escalate_to_admin.py` (รายวัน, self-gate ด้วย `ESCALATE_LEAD_DAYS`
= 1 วันก่อนวันที่ 1) จะส่งการ์ดให้ **admin** (`routing_rule.admin_upn`) กดแทนได้ โดย:
- escalate = **เพิ่มผู้กด ไม่ตัดสิทธิ์** — owner ยังกดได้, ใครกดก่อนได้ก่อน (optimistic lock เดิมกัน race)
- mark `escalated_at` (atomic, กัน escalate ซ้ำ) + resend `card_version+1` ให้ admin (ป้าย Escalated)
- callback authz ยอมรับทั้ง **owner และ admin**; บันทึก `responder_role` (OWNER/ADMIN) +
  `acted_on_behalf_of` (ถ้า admin กด = UPN ของ owner) → audit ตอบได้ว่า "ใครกดจริง กดแทนใคร"

---

## 2. `approval.approval_log` — audit ของ callback
1 แถว = 1 event (1 ครั้งที่ Power Automate ยิงผลกลับ) · PK `event_id`
ไว้ทำ **idempotency** (ยิงซ้ำ event เดิม = ไม่ประมวลซ้ำ) + trace

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `event_id` | id ของ callback (PK — ยิงซ้ำ id เดิม = idempotent) |
| `request_id` / `cycle_id` / `card_version` | trace กลับหา status แถวไหน + เวอร์ชันไหน |
| `decision` | APPROVE / REJECT |
| `responded_by` / `responded_at` | ใครกด + กดเมื่อไหร่ (จาก callback) |
| `received_at` | callback เข้ามาเมื่อไหร่ |
| `source_key` / `routing_value` | context |
| `processing_status` | PROCESSING / COMPLETED / FAILED |
| `processed_at` | ประมวลผลเสร็จเมื่อไหร่ |
| `error_type` / `retry_count` | ชื่อ exception class ถ้าประมวลผลล้ม (เช่น `ProgrammingError`; NULL = ไม่มี error) + retry กี่ครั้ง (`context_json` / `error_message` ถอนแล้ว — `sql/migrate_approval_log_drop_context_errmsg.sql`) |
| `responder_role` | **OWNER / ADMIN** — event นี้กดในฐานะอะไร |
| `acted_on_behalf_of` | ถ้า ADMIN กดแทน: **UPN ของ owner** ที่ถูกกดแทน (null ถ้า owner กดเอง) |

---

## 3. `approval.scan_load_log` — log ทุกการทำงาน
1 แถว = 1 การทำงาน (merge 1 คู่ / closure / snapshot) · PK `log_id`
เป็น **audit trail** ว่าแต่ละรอบ merge อะไรไปบ้าง

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `log_id` | PK รันเลข |
| `run_id` | uuid ต่อ 1 รอบ scan (group ทุก source ในรอบเดียว) |
| `cycle_id` / `source_key` / `company_code` | รอบ + คู่ที่ทำ (snapshot = NULL) |
| `result` | **LOADED / SKIPPED_EMPTY_SOURCE / NO_CONFIG / REJECTED_OLDER_CYCLE / FAILED_DQ / FAILED_* / CLOSED / SNAPSHOT***  (BAD_CONFIG/DRY_RUN ถอนแล้ว — `sql/migrate_scan_load_log_result_drop_badcfg_dryrun.sql`) |
| `source_count` | source มีกี่แถว |
| `active_before` | active ใน target ก่อนโหลด |
| `inserted_count` / `updated_count` / `deleted_count` / `nochange_count` | เปลี่ยนกี่แถว |
| `dry_run` | เป็นการลอง (ไม่เขียนจริง) |
| `post_snapshot` | merge นี้เกิด **หลัง** snapshot ของรอบถ่ายไปแล้วหรือไม่ (approve มาช้า) |
| `source_as_of` | ข้อมูล source สด ณ เวลาไหน |
| `error_message` | error / FORCED / blocked=... |
| `started_at` / `finished_at` | เริ่ม/เสร็จ |

---

# กลุ่ม B — Config

## 4. `approval.source_registry` — ทะเบียน source
1 แถว = 1 source · PK `source_key`
บอกว่า source นี้ข้อมูลอยู่ตารางไหน, อ่านผ่าน view ไหน, SLA เท่าไหร่

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `source_key` | รหัส source (PK) เช่น HR_POSITION |
| `source_system` | NON_SAP / SAP |
| `source_table` | ตารางดิบของ source |
| `staging_table` | ตาราง staging (ถ้ามี) |
| `routing_col` | คอลัมน์ที่ตัดเส้นทาง เช่น company_code |
| `id_col` | business key |
| `approval_type` | HR / FINANCE |
| `active` | เปิดใช้งานไหม |
| `src_view` | **ชี้ตาราง ODS canonical** `dbo.ods_<source_key>` (unified merge อ่านจากนี่ — เป็น table ไม่ใช่ view) |
| `expected_refresh_days` | SLA — ข้อมูลควรสดทุกกี่วัน (default 30) |
| `grace_days` | ผ่อนผัน SLA กี่วัน (default 0) |
| `delete_threshold_pct` | ลบเกินกี่ % ของ active = กัน (guard ลบยกชุดพลาด) |
| `status_col` | คอลัมน์สถานะ (legacy HR ใช้ group นับ) |
| `layout` | `WIDE` = `src_view` ชี้ view ของ `hr` ตรงๆ และระบบคัดลอกทีละคอลัมน์ · `CANONICAL` (ค่าเริ่มต้น) = โครง 7 คอลัมน์แบบเดิม — ดู `docs/wide_layout.md` (เพิ่มด้วย `sql/migrate_registry_layout.sql`) |
| `updated_at` | แก้ล่าสุด |

> แถวที่ใช้งานอยู่: `NON_SAP_UPPC` (`hr.v_non_sap_uppc`), `SAP_0250` … `SAP_7540` (`hr.v_sap_<บริษัท>`, 9 บริษัท) ทั้งหมดเป็น `WIDE`
> ส่วน `HR_POSITION` เป็น `CANONICAL` แต่เลิกใช้แล้ว (rule ปิดทั้งหมด)

## 5. `approval.routing_rule` — map source+company → approver
1 แถว = 1 (source_key, routing_value) · PK `(source_key, routing_value)` · FK → source_registry

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `source_key` | source (FK) |
| `routing_value` | company/หน่วย (CS_AS → 'AB01' กับ 'ab01' คนละแถว) |
| `approver_upn` | อีเมลผู้อนุมัติ (data owner) |
| `approver_object_id` | Entra object id (GUID) — prod ควรใช้ยืนยันแทน UPN |
| `admin_upn` | **อีเมล admin ที่กดแทนได้เมื่อ escalate** (owner ไม่ว่าง) — null = คู่นี้ escalate ไม่ได้ |
| `admin_object_id` | Entra object id ของ admin — ใช้ยืนยันตอน admin กดแทน (fallback เป็น UPN ถ้าว่าง) |
| `target_table` | ปลายทาง |
| `active` | เปิดใช้งานไหม |
| `closed_from_cycle` | **บริษัทปิดตั้งแต่รอบไหน** (CHAR(7)) — closure มาร์ค DELETED ตั้งแต่รอบนี้ |
| `updated_at` | แก้ล่าสุด |

## 6. `approval.target_field_map` — map คอลัมน์ (ยังไม่ใช้ใน POC)
ไว้ map source column → target column. POC unified ใช้ view canonical แทน จึงยังไม่ใช้ตารางนี้

---

# กลุ่ม C — Unified data

## 7. `dbo.non_sap_target` — ★ ตารางรวมปลายทาง (ทุก source)

> ⚠️ **ตอนนี้ `dbo.non_sap_target` (และ `dbo.sap_target`) เป็นตารางแบบ WIDE** — คอลัมน์ข้อมูลเหมือน `hr`
> (non-SAP 69 คอลัมน์, SAP 312 คอลัมน์) + คอลัมน์ควบคุมเดียวกับตารางนี้ (`row_sk`, `row_hash`, `valid_from/to`,
> `is_active`, `row_state`, lineage) แต่ **ไม่มี** `record_name`, `record_status`, `effective_date`, `attributes_json`
> รายละเอียดอยู่ที่ `docs/wide_layout.md` · ตารางที่อธิบายด้านล่างนี้ (7 คอลัมน์) ตอนนี้ชื่อ `dbo.non_sap_target_old7`
> (SAP: `dbo.sap_target_old7`) และมีคอลัมน์ cancel ที่ถอดไปแล้วตาม `sql/migrate_drop_cancel.sql`

1 แถว = 1 **เวอร์ชัน** ของ record · PK `row_sk` (surrogate)
รวม 20+ source ไว้ตารางเดียว กันข้อมูลข้าม source ปนกันด้วย `source_key`

**UQ_non_sap_active** `(source_key, company_code, business_key) WHERE is_active=1`
= 1 record มี active ได้แถวเดียว (หัวใจกันปน)

| กลุ่ม | คอลัมน์ | ใช้ทำอะไร |
|---|---|---|
| **key** | `source_key` | มาจาก source ไหน — scope ทุก operation |
| | `company_code` | บริษัท (routing_value) |
| | `business_key` | รหัส record จริงฝั่ง source |
| **data (canonical)** | `record_name` | ชื่อ/คำอธิบายหลัก |
| | `record_status` | สถานะ **ค่าดิบ** (ยังไม่ map) |
| | `effective_date` | วันที่มีผล |
| | `attributes_json` | field พิเศษต่อ source เป็น JSON (NULL ไม่เป็น key) |
| **version** | `row_hash` | SHA2_256 ของ canonical — ตรวจ "เปลี่ยนไหม" |
| | `valid_from` | เวอร์ชันเริ่มเมื่อไหร่ |
| | `valid_to` | เวอร์ชันปิดเมื่อไหร่ (active = NULL) |
| | `is_active` | 1 = เวอร์ชันปัจจุบัน |
| | `row_state` | ACTIVE / DELETED (tombstone) / CANCELLED |
| **lineage** | `source_system` | default NON_SAP |
| | `cycle_id` | รอบ YYYY-MM (CHAR(7) + CHECK) |
| | `request_id` | รหัสคำขอ/การเรียก merge |
| | `load_batch_key` | `cycle:source:company` — cancel ใช้จับ batch |
| | `loaded_at` | โหลดแถวนี้เมื่อไหร่ |
| | `source_as_of` | ข้อมูล source สด ณ เวลาไหน (คำนวณ STALE) |
| | `deleted_at` | ถูกมาร์ค DELETED เมื่อไหร่ |
| **cancel** | `cancel_event_id` / `cancelled_at` / `cancel_reason` | ข้อมูลยกเลิก (Flow 5) |

## 8. `ops.source_load_status` — freshness ล่าสุด (1 แถว/คู่)
PK `(source_key, company_code)` · เก็บแค่ค่าล่าสุด (ประวัติอยู่ใน scan_load_log)

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `source_key` / `company_code` | คู่ที่ track |
| `last_cycle_id` | รอบล่าสุดที่โหลดสำเร็จ |
| `last_result` | ผลล่าสุด (LOADED/SKIPPED_EMPTY_SOURCE/CLOSED/FAILED...) |
| `last_loaded_at` | โหลดสำเร็จล่าสุดเมื่อไหร่ |
| `last_attempt_at` | พยายามล่าสุด (รวม fail) |
| `source_as_of` | ข้อมูล source สด ณ เวลาไหน |
| `active_rows` | จำนวนแถว active ปัจจุบัน |

## 9. `ops.v_source_freshness` — VIEW แปลงเป็น flag
คำนวณจาก source_load_status + routing_rule + source_registry

| flag | เงื่อนไข |
|---|---|
| `NEVER_LOADED` | ไม่เคยโหลด |
| `CLOSED` | บริษัทปิดแล้ว |
| `FAILING` | last_result ไม่ใช่ LOADED/SKIPPED_EMPTY_SOURCE/CLOSED |
| `STALE` | ข้อมูลเก่ากว่า expected_refresh_days + grace_days |
| `OK` | สดและโหลดสำเร็จ |

## 10. `ops.v_source_sla_history` — VIEW ประวัติโหลดช้า
`days_over_sla = DATEDIFF(วันแรกของ cycle → finished) − expected_refresh_days`
(บวก = ช้ากว่ากำหนด). filter result ไม่ใช่ SNAPSHOT* และ dry_run=0

## 11. ตาราง ODS canonical ต่อ source (`dbo.ods_<SOURCE>`)
source ทุกตัวเป็นข้อมูล HR จากหลายที่ (หลายระบบต้นทาง) แต่ถูกรวม/standardize ไว้ใน ODS แล้ว
→ **คนละตาราง แต่โครงเหมือนกันเป๊ะ (canonical 7 คอลัมน์)** จึง **ไม่ต้องมี view แปลง**
`company_code, business_key, record_name, record_status, effective_date, attributes_json, source_as_of`
`registry.src_view` ชี้ตาราง ODS ตรง ๆ (merge อ่าน `SELECT * FROM <table>` ได้เหมือน view + contract check เช็กคอลัมน์ครบ)
POC มี 3 ตาราง: `dbo.ods_hr_position`, `dbo.ods_source_b`, `dbo.ods_source_c`
> เพิ่ม source จริง = มีตาราง ODS canonical (ปกติทีม ODS ทำให้) + ลงทะเบียน registry ชี้ตรง (ไม่แตะโค้ด, ไม่ต้องสร้าง view) — ดู `sql/ods_source_template.sql`

## 12. `dbo.NON_SAP_<yyyyMM>` — snapshot รายเดือน (freeze)
PK `(source_key, company_code, business_key)` · ถ่ายภาพ non_sap_target เฉพาะ `is_active=1`
คอลัมน์ = เหมือน non_sap_target **บวก** `snapshot_cycle` + `snapshot_taken_at`
> แบบ WIDE: ตารางนี้คัดจาก `dbo.non_sap_target` / `dbo.sap_target` ทุกคอลัมน์ **ยกเว้น `row_sk`** (non-SAP 86 คอลัมน์, SAP 329 คอลัมน์)
> ระบบที่มี source แบบ WIDE และ CANONICAL active ปนกัน snapshot นี้จะถูก BLOCKED

> ⚠️ อย่าสับสนกับ `approval_snapshot` (ข้อ 13/14): ตัวนี้ = ภาพ **target หลัง merge** สิ้นเดือน
> (ไว้ตรวจย้อนหลัง). ส่วน `approval_snapshot` = ภาพ **ODS ตอนส่งการ์ด** (ชุดที่ผู้อนุมัติเห็น).

## 13. `approval.approval_snapshot_header` — หัวของภาพตอนส่งการ์ด (1 แถว/scope)
PK `snapshot_header_id` · UNIQUE `(cycle_id, source_key, company_code, card_version)`
1 แถวต่อ "การ์ด 1 ใบ" (scope = cycle+source+company+card_version). เก็บ:
`row_count` (จำนวนแถวในภาพ — แยก "ว่างจริง=0" จาก "ไม่มีภาพ"), `request_id`, `captured_at`
> UNIQUE เป็นตัวกัน clone ซ้ำที่ชั้น DB (ส่งรัว/retry → ภาพเดิม ไม่ซ้ำ)

## 14. `approval.approval_snapshot` — rows ของภาพตอนส่งการ์ด (ชุดที่ผู้อนุมัติเห็น)
PK `snapshot_id` · FK → header · UNIQUE `(snapshot_header_id, business_key)`
เก็บ **สำเนา ODS 7 canonical ณ เวลากดส่งการ์ด** (normalize/TRIM แล้ว) —
`merge` อ่านจากตารางนี้แทน ODS สด เพื่อให้ "ชุดที่อนุมัติ = ชุดที่โหลด" (ดูหลักการด้านล่าง)
> แบบ WIDE ใช้ตารางแยกตามระบบแทนตารางนี้: `approval.approval_snapshot_non_sap` (77 คอลัมน์) และ
> `approval.approval_snapshot_sap` (320 คอลัมน์) ผูกกับ header เดียวกัน (ข้อ 13) และใช้ `source_key` แยก source

---

# หลักการทำงาน — Snapshot ตอนส่งการ์ด (`snapshot_source.clone_on_send`) ★ ป้องกัน ODS เปลี่ยนระหว่างรออนุมัติ

**ปัญหาที่แก้:** ลูกค้าแก้ ODS ระหว่างรออนุมัติ → ถ้าอ่าน ODS สด ผู้อนุมัติ/การ merge จะเห็นค่าที่แก้
ไม่ใช่ชุดที่ส่งไป. **หลักการ: ถ่ายสำเนา ODS ณ เวลากดส่งการ์ด แล้วทุกอย่างยึดสำเนานั้น.**

```
ส่งการ์ด (send_card.py):
  1. clone_on_send : SELECT ODS (ที่ src_view ชี้) ของ (source, company) ทั้งหมด ณ เวลานี้
       -> INSERT header + rows (INSERT...SELECT statement เดียว) ใต้ SNAPSHOT isolation
       -> normalize TRIM/CAST ตอน clone (ค่าใน snapshot = ค่าที่ merge จะ hash)
       -> idempotent : ส่งซ้ำ version เดิม = ภาพเดิม (ชน UNIQUE = no-op)
  2. การ์ด count/breakdown + ปุ่ม View records อ่านจาก snapshot (ไม่ใช่ ODS)
  3. ยิง Power Automate
  4. register_send -> PENDING

ผู้อนุมัติเปิดการ์ด -> เห็นภาพจาก snapshot (ODS เปลี่ยนไปแล้วก็ไม่กระทบ)

Approve -> merge (ดูด้านล่าง: อ่านจาก snapshot ของ card_version ที่อนุมัติ)
Reject  -> ไม่แตะ target (snapshot ค้างไว้เป็นหลักฐาน ลบตาม retention by-lifecycle)
```

**ทำไมถ่ายภาพ "เต็มทั้ง company" ไม่ใช่แค่แถวที่แก้:** merge มี delete detection (แถวที่หายจาก
ชุด = DELETED). ถ้าเก็บแค่ subset merge จะเข้าใจผิดว่าแถวอื่นถูกลบ → ต้องเก็บภาพเต็ม = ชุดที่ผู้อนุมัติเห็นจริง.

**แยก "ว่างจริง" จาก "ไม่มีภาพ" ด้วย header:** ODS ว่างตอนส่ง → header มี row_count=0 → merge =
`SKIPPED_EMPTY_SOURCE`; ไม่เคย clone (การ์ดเก่า) → ไม่มี header → merge = `FAILED_NO_SNAPSHOT`
(ไม่ fallback ไปอ่าน ODS สด — รักษาหลักการ).

---

# หลักการทำงาน — Merge (`unified_load.merge_one`) — อ่านจาก snapshot ★ อัปเดต

merge 1 (source, company, cycle) ทำใน **transaction เดียว** — **อ่านจาก `approval_snapshot`
ของ card_version ที่ APPROVED** (ไม่ใช่ ODS สด):
```
1. หา card_version ที่ APPROVED จาก approval_status (ใบล่าสุดที่อนุมัติ)
2. ตัดสินจาก header ก่อนแตะ rows:
     ไม่มี header          -> FAILED_NO_SNAPSHOT  (การ์ดเก่า/ไม่เคย clone)
     header row_count = 0  -> SKIPPED_EMPTY_SOURCE (ODS ว่างตอนส่ง)
     rows != header.row_count -> FAILED_SNAPSHOT_INCOMPLETE (ภาพค้าง/เพี้ยน)
3. applock : ล็อกต่อ (source, company) กัน merge ชนกัน
4. cycle guard : cycle < last_cycle = REJECTED_OLDER_CYCLE (กันรอบเก่าทับใหม่)
5. DQ : NULL/ซ้ำ business_key = FAILED_DQ
6. delete threshold : ลบเกินเกณฑ์ = FAILED_DELETE_THRESHOLD (closure ข้าม)
7. MERGE 3 สเต็ป (อ่านจาก snapshot; scope source_key + company ทุก op):
     _close_changed  : row_hash เปลี่ยน -> ปิดเวอร์ชันเก่า (is_active=0)
     _insert_new     : key ใหม่/ตัวที่เพิ่งปิด -> insert แถว ACTIVE ใหม่
     _delete_detect  : หายจาก snapshot -> insert แถว row_state=DELETED (ไม่ลบจริง)
8. update ops.source_load_status (freshness)
9. insert scan_load_log
10. commit
```

> **เปลี่ยนจากเดิม:** merge เดิมอ่าน `src_view` (ODS) ตรง + contract check ตอน merge.
> ตอนนี้ merge อ่าน **snapshot** — ปัญหา config (ODS ขาดคอลัมน์) ถูกจับตั้งแต่ตอน **clone**
> (ส่งการ์ด) ไม่ใช่ตอน merge. closing run (`is_closing_run=True`) ยังไม่อ่าน snapshot (ปิดบริษัท
> = ลบทั้ง scope ไม่ต้องมีภาพ).

**row_hash** = `SHA2_256(record_name | record_status | effective_date | attributes_json)`
→ hash ตรง = ไม่ UPDATE ปลอม (นับเป็น nochange). snapshot normalize/TRIM แล้ว → ไม่ UPDATE ปลอมรอบแรก

**กันปน**: ทุก query มี `WHERE source_key=? AND company_code=?` → merge A ไม่แตะ B

**closure** (`run_closures`): คู่ที่ `closed_from_cycle <= cycle` และยังไม่ CLOSED →
มาร์คทุกแถวเป็น DELETED, result=CLOSED, bypass delete threshold (ไม่อ่าน snapshot)

---

# หลักการทำงาน — Snapshot (`snapshot_unified.snapshot`)

ถ่ายภาพ non_sap_target (is_active=1) ลง `NON_SAP_<yyyyMM>` = freeze สิ้นเดือน
ทำเป็น **4 เฟส (atomic ด้วย swap)**:
```
1. guard ความครบ : ทุกคู่ใน routing_rule (active, NON_SAP) ต้องโหลดครบ cycle นั้น
                    ไม่ครบ = BLOCKED (exit 2) บอกว่าขาดคู่ไหน (กลุ่ม A/B/C)
2. CREATE __tmp   : copy is_active=1 ภายใต้ SNAPSHOT isolation (ไม่ block merge)
3. ADD PK         : (source_key, company_code, business_key)
4. sp_rename swap : สลับ __tmp เป็นตารางจริง (atomic) + log SNAPSHOT
```
exit code: 0 = OK/SKIPPED · 2 = BLOCKED · 1 = FAILED

**post_snapshot**: ถ้า snapshot ถ่ายไปแล้ว มี approve/merge มาทีหลัง → log ติด flag
`post_snapshot=1` (รู้ว่า approve ช้ากว่าภาพสิ้นเดือน — อาจต้อง snapshot ซ้ำด้วย --overwrite)

---

# flow รายเดือน (`scan_unified` — ตัวที่ scheduler เรียกวันที่ 1)

```
scan_unified(cycle):
  1. scan approval_status : APPROVED, responded < cutoff, load_status NOT IN (LOADED, SUPERSEDED)
  2. 1 (source, company) 1 อัน (responded ล่าสุด; ที่เหลือ SUPERSEDED)
  3. วนแต่ละอัน -> merge_one(source, company, cycle)
       LOADED -> mark load_status=LOADED + loaded_at
       อื่น   -> mark FAILED (any_fail=True)
  4. run_closures(cycle)
  5. snapshot (เฉพาะเมื่อไม่มี merge/closure fail)
```

```mermaid
sequenceDiagram
    autonumber
    actor U as User (Approver)
    participant PA as Power Automate
    participant ST as approval_status
    participant SC as scan_unified
    participant SND as send_card
    participant ODS as dbo.ods_SOURCE
    participant SNP as approval_snapshot
    participant ML as merge_one
    participant T as non_sap_target
    participant OPS as source_load_status
    participant LOG as scan_load_log
    participant SNAP as NON_SAP_yyyyMM

    Note over SND: ตอนส่งการ์ด
    SND->>ODS: clone_on_send: SELECT ODS ณ เวลานี้
    SND->>SNP: INSERT header + rows (ภาพที่อนุมัติ)
    SND->>PA: ยิงการ์ด (count/view จาก snapshot)
    PA->>ST: register PENDING
    U->>PA: กด Approve
    PA->>ST: status = APPROVED
    Note over SC: วันที่ 1 (scheduler)
    SC->>ST: scan APPROVED (ยังไม่ LOADED)
    loop ทุก source ที่ approve
        SC->>ML: merge_one(source, company, cycle, card_version)
        ML->>SNP: อ่านภาพของ card_version ที่อนุมัติ (ไม่ใช่ ODS สด)
        ML->>T: MERGE 3 สเต็ป (scope source_key+company)
        ML->>OPS: update freshness
        ML->>LOG: insert log
        SC->>ST: mark load_status=LOADED + loaded_at
    end
    SC->>ML: run_closures(cycle)
    ML->>T: มาร์ค DELETED บริษัทปิด (CLOSED)
    alt ไม่มี fail
        SC->>SNAP: snapshot (guard → copy is_active=1 → swap)
        SNAP->>LOG: log SNAPSHOT
    else มี fail
        SC-->>SC: ข้าม snapshot
    end
```

---

# วิธีดู log / ข้อมูล

```powershell
.\run\show-log.ps1 -Filter HR_POSITION   # log merge/closure/snapshot + freshness + SLA
```
```sql
SELECT * FROM approval.scan_load_log WHERE result NOT LIKE 'SNAPSHOT%' ORDER BY log_id DESC;
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag;
SELECT * FROM dbo.non_sap_target WHERE source_key = 'HR_POSITION' ORDER BY company_code, business_key, row_sk;
SELECT * FROM dbo.NON_SAP_202701;
```

> หมายเหตุ: `applied_scd2_keys` (มรดก Databricks) ถูก deprecate/drop แล้ว —
> batch key (`load_batch_key`) อยู่ใน `non_sap_target` เท่านั้น (ถอดออกจาก approval_status แล้ว)

---

# ทำไมถึงออกแบบแบบนี้ (design rationale)

เหตุผลเบื้องหลังการตัดสินใจหลัก — เพื่อให้คนที่มาทีหลังเข้าใจว่า "ทำไมไม่ทำอีกแบบ"

## 1. ตารางเดียว (`non_sap_target`) — ไม่แยกตารางต่อ source
**ปัญหา:** 20+ source ถ้าแยกตาราง = 20+ ตาราง + 20+ loader + 20+ snapshot + Power BI ต้อง union 20+ ที่
→ ดูแลไม่ไหว, เพิ่ม source ทีต้องแตะหลายจุด
**ทางเลือก:** ตารางเดียว รวมทุก source กันข้อมูลข้าม source ปนกันด้วย `source_key` ใน business key
**แลกกับ:** ต้อง scope `source_key` ทุก operation เคร่งครัด → มี `UQ_non_sap_active (source_key,
company_code, business_key) WHERE is_active=1` + ทุก query filter `source_key` เสมอ
**ได้:** เพิ่ม source = insert registry 1 แถว (ไม่สร้าง object ใหม่), Power BI query ที่เดียว

## 2. ODS canonical — ทุก source โครงเหมือนกัน (ไม่มี view แปลง)
> ⚠️ **ข้อนี้ถูกแทนที่แล้ว** ข้อมูลจริงใน `hr` ไม่ได้เป็น canonical 7 คอลัมน์ (มีแค่ 2 รูปแบบ: non-SAP 72 / SAP 315 คอลัมน์)
> จึงเปลี่ยนไปให้ตารางปลายทางและ snapshot มีคอลัมน์เหมือน `hr` ตรงๆ แทน ดู `docs/wide_layout.md` หัวข้อ 1
> ข้อ "ตารางเดียว ไม่แยกต่อ source" (ข้อ 1) ยังใช้อยู่: non-SAP ตารางเดียว SAP ตารางเดียว
**บริบท:** source ทุกตัวเป็นข้อมูล HR จากหลายที่ แต่รวม/standardize ใน ODS แล้ว →
คนละตาราง **แต่โครงเหมือนกันเป๊ะ (canonical)**
**ทางเลือก:** `registry.src_view` ชี้ตาราง ODS ตรง ๆ — ไม่ต้องมี view แปลง (เพราะ canonical อยู่แล้ว)
merge อ่าน `SELECT * FROM <table>` ได้เหมือน view + `contract check` (describe) เช็กว่าตารางมี
canonical 7 คอลัมน์ครบ (ขาด/ชนิดผิด = error ตอน clone ส่งการ์ด → source พังตัวเดียวไม่ทำ target พัง)
**ได้:** (ก) engine ตัวเดียวรองรับทุก source (ข) เพิ่ม source = ลงทะเบียน registry ชี้ตาราง ODS
(ไม่แตะโค้ด ไม่ต้องเขียน view)
**หมายเหตุ:** ถ้าในอนาคตมี source ที่โครง**ต่าง**จาก canonical → ทำ view ครอบให้เป็น canonical
แล้วชี้ src_view ไป view นั้น (engine รองรับทั้ง table และ view เพราะมองเป็น "object" เหมือนกัน)

## 2.5 Snapshot ตอนส่งการ์ด — "ชุดที่อนุมัติ = ชุดที่โหลด" ★ (ดีไซน์เต็ม: design_approval_snapshot.md)
**ปัญหา (ที่ VP กังวล):** ลูกค้าแก้ ODS ระหว่างรออนุมัติ. ถ้าการ์ด/merge อ่าน ODS สด →
ผู้อนุมัติเห็นค่าที่แก้แล้ว (เช่น credit 1,000,000 → 2,000,000) และ merge โหลดชุดที่ไม่มีใครอนุมัติ
**ทางเลือก:** ตอนกดส่งการ์ด `clone_on_send` ถ่ายสำเนา ODS ของ (source, company) **ทั้งหมด** ณ
เวลานั้น ลง `approval_snapshot` (header + rows). จากนั้น: การ์ด, ปุ่ม View records, **และการ merge**
อ่านจาก snapshot ไม่ใช่ ODS สด. ODS เปลี่ยนหลังส่ง = ไม่กระทบ.
**แลกกับ:** ต้องถ่ายภาพเต็มทั้ง company (ไม่ใช่แค่แถวที่แก้) เพราะ delete detection ต้องเห็นชุดเต็ม +
เพิ่ม 2 ตาราง (header แยก "ว่างจริง" จาก "ไม่มีภาพ") + clone ต้องใต้ SNAPSHOT isolation (กันอ่านซ้ำ/
ข้ามแถวตอนมีคนแก้พร้อมกัน) + retention ของ snapshot เป็น by-lifecycle (ลบเฉพาะ request ที่จบแล้ว)
**ได้:** immutability ตั้งแต่กดส่งถึง merge — ผู้อนุมัติเห็นชุดไหน target ได้ชุดนั้นเป๊ะ (verify 12/12 บน DB จริง)
**immutable ต่อ card_version:** resend = ภาพใหม่ (เก็บเก่าไว้ audit), merge หยิบ version ที่ APPROVED

## 3. Soft-delete (row_state=DELETED) — ไม่ลบจริง
**ปัญหา:** ข้อมูลผ่านการอนุมัติแล้ว ลบจริง = เสีย audit + ย้อนไม่ได้ + snapshot เก่าอ้างอิงไม่ได้
**ทางเลือก:** หายจาก source → ไม่ลบ แต่เพิ่มแถว tombstone (`row_state=DELETED`, `deleted_at`)
**ได้:** รู้ว่าเคยมีแล้วถูกลบเมื่อไหร่, snapshot ย้อนดูได้, cancel กู้คืนได้, มี delete-threshold guard
กันลบยกชุดพลาด (source ส่งไฟล์ว่างมาผิด → ไม่ล้าง target เกลี้ยง)

## 4. row_hash + versioning (SCD2-style)
**ปัญหา:** ถ้า merge แล้ว UPDATE ทุกแถวทุกครั้ง → version history บวมเปล่า + แยกไม่ออกว่าอะไรเปลี่ยนจริง
**ทางเลือก:** `row_hash = SHA2_256(canonical)` เทียบก่อน → ตรง = ข้าม (nochange), ต่าง = ปิดเก่า + insert ใหม่
**ได้:** merge ซ้ำ idempotent, version history สะอาด (มีเฉพาะการเปลี่ยนจริง), เทียบได้ว่าเวอร์ชันไหนต่างกันตรงไหน
**รายละเอียด:** hash ที่ canonical เท่านั้น + status ค่าดิบ + คั่น NCHAR(31) + view TRIM ให้แล้ว →
hash นิ่งข้ามรอบ (deterministic) ไม่ผันผวนเพราะ whitespace/ชนิดข้อมูล

## 5. cycle guard (REJECTED_OLDER_CYCLE) — async-safe
**ปัญหา:** ถ้ารองรับ worker หลายตัว/approve ข้ามเดือน — เดือน 11 โหลดแล้ว เดือน 10 เพิ่งมาถึง → ทับของใหม่
**ทางเลือก:** ถือ applock ต่อ (source, company) → อ่าน `last_cycle_id` → ถ้า cycle ที่จะโหลด < last = ปฏิเสธ
**ได้:** รอบเก่าทับรอบใหม่ไม่ได้ แม้มาช้า/สลับลำดับ (พร้อมขยายเป็น async queue ในอนาคต)

## 6. freshness แยกเป็น status table + view
**ปัญหา:** อยากรู้ว่า source ไหน "ไม่ได้อัปเดตนานแล้ว" โดยไม่ต้อง scan ทั้ง target
**ทางเลือก:** `ops.source_load_status` เก็บสถานะล่าสุดต่อคู่ (1 แถว) + view แปลงเป็น flag
**ได้:** Power BI / alert ดู freshness ได้เร็ว · REJECTED/CANCELLED ไม่แตะ status (freshness ไม่ FAILING ปลอม)
· cancel recompute status จาก log (สะท้อนข้อมูลที่อยู่ใน target จริง)

## 7. snapshot — guard ความครบ + atomic swap
**ปัญหา:** snapshot ที่ถ่ายตอนข้อมูลไม่ครบ = ภาพผิด (บริษัทหายเฉย ๆ) · ถ่ายกลางคันเจอตารางครึ่ง ๆ
**ทางเลือก:** (ก) guard บังคับทุกคู่ใน routing_rule โหลดครบก่อน ไม่ครบ = BLOCKED (exit 2)
(ข) เขียน __tmp แล้ว `sp_rename` swap แบบ atomic (ค) อ่านด้วย SNAPSHOT isolation (ไม่ block merge)
**ได้:** ภาพสิ้นเดือนครบจริง, ไม่มีช่วงตารางพัง, snapshot ไม่หน่วง merge

## 8. แยก scan_unified ออกจาก merge engine
**ปัญหา:** ถ้า logic scan+merge รวมก้อนเดียว → ใช้ซ้ำไม่ได้ (callback per-approval vs batch รายเดือน)
**ทางเลือก:** `merge_one` = เครื่อง merge บริสุทธิ์ (1 คู่) · `scan_unified` = สมอง scan APPROVED แล้วเรียก merge_one
**ได้:** merge_one ใช้ได้ทั้ง per-approval (callback เรียกตรง) และ batch (scan_unified วน) โดยไม่ซ้ำ logic +
cycle guard/contract check อยู่ที่ merge_one จุดเดียว ทุก caller ได้พฤติกรรมเดียวกัน

## 9. load_batch_key เป็นตัวเชื่อม cancel (เลิก applied_scd2_keys)
**ปัญหา:** ระบบเดิม (Databricks) ใช้ `applied_scd2_keys` (JSON array) — ซ้ำซ้อนกับ load_batch_key, งงว่าใช้ตัวไหน
**ทางเลือก:** ใช้ `load_batch_key` (`cycle:source:company`) ตัวเดียว ทำทั้ง idempotent + ตัวเชื่อม cancel
**ได้:** cancel จับแถวใน target ด้วย `load_batch_key` ตรง ๆ, ไม่มีคอลัมน์ซ้ำซ้อน (applied_scd2_keys drop แล้ว)
**อัปเดต:** cancel ตัดสินใจทำแบบ manual จึงถอด `approval_status.load_batch_key` แล้ว
(`sql/migrate_drop_comment_apptype_batchkey.sql`) — `load_batch_key` เหลือเฉพาะใน `non_sap_target`
(manual cancel หา batch ด้วย cycle/source/company)

## 10. collation CS_AS บน key + COLLATE ตอน join view
**ปัญหา:** DB default เป็น CI (case-insensitive) แต่ business key ต้องแยก 'AB01' กับ 'ab01' + view (CI) join
target (CS_AS) จะชน collation error
**ทางเลือก:** key ทุกตัวใน target/registry/status เป็น `Latin1_General_100_CS_AS` + merge ใส่ `COLLATE`
ตอน join view เอง
**ได้:** business key ตรงเป๊ะ (ไม่ case-fold ปนกัน), join ข้าม collation ไม่ error

---

## สรุปปรัชญา

> **"เพิ่ม source ใหม่ = ลงทะเบียน source 1 แถว (`scripts/register_wide_source.py`) + แถวผู้อนุมัติใน SharePoint List ไม่แตะโค้ด"**
> (แบบ WIDE: ไม่ต้องเขียน view เพราะตารางใน `hr` โครงสร้างตรงกับตารางปลายทางอยู่แล้ว — ดู `docs/wide_layout.md`)
> ทุกการตัดสินใจเอียงไปทาง: ขยายง่าย (config/view-driven), ปลอดภัยต่อข้อมูลที่อนุมัติแล้ว
> (soft-delete + audit + guard), และ idempotent/async-safe (hash + cycle guard + applock)
