# Log ในระบบ — แต่ละตัวทำงานต่างกันยังไง

เอกสารนี้อธิบายว่าระบบมีตาราง/ไฟล์ที่ทำหน้าที่ log อะไรบ้าง ถูกเขียนตอนไหน และต่างกันอย่างไร (ทับของเก่า vs สะสมประวัติ)
รายละเอียดทุกคอลัมน์ดู `docs/log_logic_detail.md` โครงสร้างตารางดู `docs/schema_reference.md`

> ที่มา: `src/approval_store.py`, `src/audit_store.py`, `src/callback_app.py`, `src/unified_load.py`,
> `src/snapshot_unified.py`, `src/sync_routing_from_sharepoint.py`, `sql/*.sql`

---

## ภาพรวม — ใครเขียนอะไร

| ตาราง / ไฟล์ | ผู้เขียน | เขียนอย่างไร |
|---|---|---|
| `approval.approval_status` | `send_card` (`register_send`), callback (`mark_decision`), `expire_and_resend` (`mark_expired`, resend), `resubmit_card` (resend ผ่าน `send_card` หลัง REJECTED/EXPIRED), `scan_unified` (`load_status`) | INSERT ตอนส่งการ์ดครั้งแรก นอกนั้น UPDATE ทับแถวเดิม |
| `approval.approval_log` | callback เท่านั้น (`audit_store`) | INSERT 1 แถวต่อ `event_id` แล้ว UPDATE สถานะย่อยของแถวนั้น |
| `approval.scan_load_log` | `merge_one`, `run_closures`, `snapshot_unified` | INSERT อย่างเดียว |
| `ops.source_load_status` | `merge_one` | upsert ทับ 1 แถวต่อ (source_key, company_code) |
| `approval.routing_rule_history` | `sync_routing_from_sharepoint.py` | INSERT อย่างเดียว |
| `approval.approval_snapshot_header` + `approval_snapshot_<non_sap\|sap>` | `send_card` (`clone_on_send`) | INSERT ครั้งเดียวต่อ (cycle, source, company, card_version) ไม่แก้ภายหลัง (ไม่ใช่ log แต่เป็นหลักฐานของสิ่งที่ผู้อนุมัติเห็น) |
| `scheduler/logs/*.log` | PowerShell wrapper ใน `scheduler/` | ไฟล์ใหม่ต่อการรัน (stdout + stderr + exit code) |

```mermaid
flowchart TB
    subgraph SYNC["Sync config (รายวัน 05:30)"]
        S1["sync_routing_from_sharepoint"]
    end
    subgraph SEND["ส่งการ์ด (send_monthly วันที่ 25 / resend / resubmit_card)"]
        A1["clone_on_send -> approval_snapshot + header"]
        A2["register_send"]
    end
    subgraph CB["คนกด (callback_app)"]
        B1["Approve / Reject"]
    end
    subgraph DAILY["งานรายวัน"]
        D1["expire_and_resend 06:00"]
    end
    subgraph MONTH["วันที่ 1 03:00 (scan_unified)"]
        C1["merge_one ต่อ source/company"]
        C2["run_closures"]
        C3["snapshot_all -> NON_SAP_yyyyMM / SAP_yyyyMM"]
    end

    S1 -->|"INSERT/UPDATE ทับ rule + INSERT 1 แถว/การเปลี่ยน<br/>(INSERT, UPDATE, DEACTIVATE)"| RH[("routing_rule_history<br/>append-only")]
    A2 -->|"แถวใหม่ = PENDING v1, action=SENT<br/>resend/resubmit: UPDATE ทับ v+1, resend_count+1, action=RESEND<br/>ล้าง responded_at/by + responder_role + load_status/loaded_at<br/>waiting = owner"| ST[("approval_status<br/>ทับของเก่า 1 แถว/การ์ด")]
    B1 -->|"mark_decision: UPDATE ... WHERE status=PENDING<br/>AND card_version ตรง AND ยังไม่หมดอายุ"| ST
    B1 -->|"claim INSERT PROCESSING -> complete COMPLETED<br/>หรือ ignore IGNORED / fail FAILED"| AL[("approval_log<br/>1 แถว/event_id")]
    D1 -->|"PENDING เลย expires_at: mark_expired -> EXPIRED<br/>ก่อนวันที่ 1 ถัดไป: resend v+1<br/>ตั้งแต่วันที่ 1 ถัดไป: EXPIRED ค้าง (lapse)"| ST
    C1 -->|"mark load_status = LOADED / SKIPPED_EMPTY_SOURCE / SKIPPED_OLDER_CYCLE / FAILED / SUPERSEDED"| ST
    C1 -->|"INSERT 1 แถว/ครั้ง (ผลสำเร็จและล้ม)"| SL[("scan_load_log<br/>append-only")]
    C2 -->|"INSERT result=CLOSED"| SL
    C3 -->|"INSERT SNAPSHOT / _SKIPPED / _BLOCKED / _FAILED"| SL
    C1 -->|"upsert ทับ (ดูเงื่อนไขใน log_logic_detail §4)"| OPS[("ops.source_load_status<br/>ทับ 1 แถว/คู่")]

    SCH["scheduler/*.ps1"] -->|"stdout/stderr + exit code"| FILE[/"scheduler/logs/*.log"/]
    SCH --> SYNC
    SCH --> SEND
    SCH --> DAILY
    SCH --> MONTH

    classDef overwrite fill:#ffe0e0,stroke:#c0392b,color:#000
    classDef append fill:#e0ffe0,stroke:#27ae60,color:#000
    classDef file fill:#e0e8ff,stroke:#2c3e9e,color:#000
    class ST,OPS overwrite
    class AL,SL,RH append
    class FILE file
```

- แดง = ทับของเก่า (`approval_status`, `ops.source_load_status`) เก็บค่าล่าสุด
- เขียว = สะสมประวัติ (`approval_log` อัปเดตเฉพาะสถานะของ event เดียวกัน, `scan_load_log` และ `routing_rule_history` INSERT อย่างเดียว) ถูกลบเฉพาะโดย retention (`scan_load_log`, `approval_log`)
- ฟ้า = ไฟล์บนดิสก์ คนละชั้นกับ DB

---

## ลอจิกรับผลอนุมัติ (`src/callback_app.py` อ่าน SharePoint List `ApprovalLog`)
ถ้าขั้นไหนไม่ผ่านจะไม่ไปขั้นถัดไป ทำทีละ item (เรียงตาม `responded_at` ก่อนสุดก่อน)
```mermaid
sequenceDiagram
    participant SP as SharePoint ApprovalLog
    participant CB as callback_app
    participant ST as approval_status
    participant AL as approval_log
    participant MAIL as อีเมล (Graph)
    CB->>SP: อ่าน item action=approve/reject, process_status new/failed/recorded
    CB->>CB: 1 validate item (responded_at, card_version, id, อีเมล) ผิด -> [Not Recorded] INVALID
    CB->>ST: 2 get(cycle_id, request_id)
    Note over CB: ไม่พบ -> UNKNOWN_REQUEST
    CB->>CB: 3 routing_rule ของ (source_key, routing_value) จากแถว status
    Note over CB: ไม่พบ -> NO_ROUTING_CONFIG
    CB->>CB: 4 responder_email ตรง owner หรือ admin (เทียบอีเมล ไม่สนตัวพิมพ์)
    Note over CB: ไม่ตรง -> NOT_OWNER_OR_ADMIN
    CB->>AL: 5 claim(event_id)
    Note over AL: ซ้ำ -> ดูผลจาก audit (COMPLETED = recorded, IGNORED = not recorded)
    CB->>ST: 6 mark_decision
    Note over ST: ไม่ผ่าน -> ignore() IGNORED (STALE_CARD / NOT_PENDING / EXPIRED)
    ST-->>CB: APPLIED
    CB->>AL: 7 complete() -> COMPLETED
    CB->>SP: process_status=recorded, ลบ item pending ของผู้รับอีกคน
    CB->>MAIL: [Recorded] ถึง responder_email
    CB->>SP: ลบ item ของผู้กด
```
ประเด็นลอจิก
- **ไม่มี HTTP/token:** ความเชื่อถือมาจากสิทธิ์เขียน List (เฉพาะ connection ของ Power Automate) และ Python อ่านด้วย Graph app-only
- **เวลา:** ใช้ `responded_at` ที่ PA เขียนตอนกด (UTC แปลงเป็น ICT) ทั้งเรียงลำดับและเช็กหมดอายุ จึงนับคำตอบที่กดก่อนหมดอายุแม้ Python อ่านทีหลัง
- **สิทธิ์:** เทียบ `responder_email` กับ owner (`approver_upn`) หรือ admin (`admin_upn`) ใน `routing_rule` ไม่ใช้ Entra object id จึงรองรับผู้อนุมัติต่าง tenant
- **ไม่บันทึก:** `UNKNOWN_REQUEST` / `NO_ROUTING_CONFIG` / `NOT_OWNER_OR_ADMIN` / ข้อมูลผิด ไม่เขียน `approval_log` (เหตุผลอยู่ในอีเมล `[Not Recorded]` และ log ของ task ไม่มีข้อมูลส่วนบุคคล) ส่วน `STALE_CARD` / `NOT_PENDING` / `EXPIRED` เขียน `IGNORED` พร้อมเหตุผลที่ `error_type`
- DB ล้ม: `process_status=failed` ไม่ลบ item รอบถัดไปลองใหม่; อีเมลล้ม: item ค้างเป็น `recorded` รอบถัดไปส่งอีเมลและลบ (ไม่บันทึกซ้ำ)
- event เดิมที่เป็น `FAILED` -> retry ได้ (เพิ่ม `retry_count`); `PROCESSING` ซ้ำ -> ข้าม ยกเว้นค้างเกิน 300 วินาที; `COMPLETED` / `IGNORED` -> ถือว่าเคยประมวลผลแล้ว
- `action=error` แจ้งผู้ดูแลแล้วลบ; `no_response` ลบ; `pending` ไม่แตะ; ปิดรอบ (`--close-cycle`) ลบ item ที่ค้างของรอบนั้นทั้งหมด

## ตารางเทียบ

| log | 1 แถว = | ตอบคำถาม | ทับ / append | guard หลัก |
|---|---|---|---|---|
| `approval_status` | 1 การ์ด (cycle, request) | ตอนนี้การ์ดสถานะอะไร / โหลดเข้า target แล้วหรือยัง | **ทับ** | conditional UPDATE + เช็ค rowcount (`status` + `card_version`) |
| `approval_log` | 1 callback event | ใครกด approve/reject เมื่อไร ผลการประมวลผล | append (อัปเดตสถานะย่อยของ event เดียวกัน) | PK `event_id` + `claim` |
| `scan_load_log` | 1 ครั้งที่ merge / closure / snapshot | merge อะไรเข้า target ผลเป็นอย่างไร | append | 1 แถวต่อครั้งที่ทำ |
| `ops.source_load_status` | 1 (source, company) | source นี้สด / ล้ม / ปิดแล้วหรือไม่ | **ทับ** | upsert ต่อคู่ ไม่ถอย `last_cycle_id` |
| `routing_rule_history` | 1 การเปลี่ยน owner/admin/active | ใครเปลี่ยน owner/admin ของบริษัทนี้เมื่อไร | append | เขียนใน transaction เดียวกับการแก้ `routing_rule` |
| `scheduler/logs/*.log` | 1 การรัน job | job ผ่านหรือล้ม | ไฟล์ใหม่ต่อการรัน | exit code |

---

## ประเด็นสำคัญ

1. **เฟส "คนกด" เขียน 2 ที่:** `approval_status` (ทับ: สถานะล่าสุด) และ `approval_log` (ประวัติ event) เมื่อกดไม่ผ่านเงื่อนไข (stale/หมดอายุ/มีคนกดไปแล้ว) `approval_status` ไม่เปลี่ยน และ `approval_log` ของ event นั้นเป็น `IGNORED`
2. **expire มีเส้นตัดรายเดือน (lapse):** `expire_and_resend` รันทุกวัน การ์ด PENDING ที่ `now >= expires_at` ถูก `mark_expired` (EXPIRED) แล้ว resend เป็น `card_version + 1` ผ่าน `send_card` (owner + admin พร้อมกัน, ถ่าย snapshot ใหม่) เมื่อถึงหรือเลย **วันที่ 1 ของเดือนถัดจาก cycle** (cycle `2026-11` → `2026-12-01`) การ์ดตกรอบโหลดแล้ว จึงคง EXPIRED ไว้ **ไม่ resend** (lapse) EXPIRED ที่ค้างเป็นสัญญาณว่าบริษัทนั้นไม่ถูกตัดสินใจทั้งรอบ และยัง resubmit ด้วยมือได้ (`resubmit` รับ REJECTED / EXPIRED)
3. **expire / resubmit ไม่เขียน `approval_log`:** เขียนที่ `approval_status` เท่านั้น เมื่อ resend ทับแถว (`responded_at`, `responded_by`, `responder_role`, `load_status`, `loaded_at` เป็น NULL) ประวัติ EXPIRED ระหว่างเดือนหายไป ยกเว้นการ์ด lapse ที่ค้างเป็น EXPIRED
4. **`scan_load_log` รับ 3 แหล่ง:** merge, closure, snapshot ลงตารางเดียวกัน และเป็นตารางที่โตเร็วสุด
5. **ผลล้มของ merge เห็นได้ 2 ที่:** แถวใน `scan_load_log` (สาเหตุ) และ `ops.source_load_status.last_result` (ผล `FAILED_*` ทำให้ `freshness_flag = FAILING` ทั้ง NON_SAP และ SAP)
6. **`error_message` / `error_type` ไม่เก็บค่าข้อมูล:** `scan_load_log.error_message` ของ `FAILED_EXCEPTION` เก็บเฉพาะชื่อ exception class กับ SQLSTATE (`src/error_text.py`) และ `approval_log.error_type` เก็บชื่อ class หรือเหตุผล `IGNORED` (ตัดเหลืออักขระ `A-Za-z0-9_.` ไม่เกิน 200 ตัว)
7. **scheduler เป็นชั้นนอกสุด:** trigger งานทั้งหมดแล้วบันทึกผลระดับ process ลงไฟล์ ไม่เกี่ยวกับ log ข้อมูลใน DB
8. **`--dry-run` = แผนล้วน ไม่เขียนอะไร ทุกงาน** (`send_card`, `_manual_resend`, `expire_and_resend`, `resubmit_card` ฯลฯ; ข้อยกเว้นเรื่อง log ของ `scan_unified` ดู `system_overview.md`). `--no-send` เขียน DB แต่ไม่ยิง Power Automate (ใช้ทดสอบ) เช่น `send_card --no-send` **เขียน snapshot + แถว PENDING**

---

## ทำไมต้องแยก (ไม่รวมเป็น log เดียว)

`approval_status` เป็น state machine (ตอบ "ตอนนี้สถานะอะไร") จึงทับของเก่าเพื่อให้ query เร็ว PK `(cycle_id, request_id)` = 1 แถวต่อการ์ด และกัน race ด้วย conditional UPDATE + เช็ค rowcount ผลคือเก็บประวัติไม่ได้ จึงมี `approval_log` แยกเก็บประวัติการกด (current-state table + audit log แยกกัน)

> ดูประวัติเต็มของ request เดียว (3 ตาราง): `py run/_show_request.py <request_id> [cycle_id]`
