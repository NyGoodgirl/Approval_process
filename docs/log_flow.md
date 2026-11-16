# Log ในระบบ — แต่ละตัวทำงานต่างกันยังไง

เอกสารนี้อธิบายว่าระบบ team_approval_poc มี log อะไรบ้าง, แต่ละตัวถูกเขียนตอนไหน,
และต่างกันยังไง (ทับของเก่า vs สะสมประวัติ)

> ที่มาของดีไซน์: `docs/schema_reference.md`, `src/approval_store.py`,
> `src/unified_load.py`, `src/snapshot_unified.py`

---

## ภาพรวม — flow chart (พร้อมลอจิก/เงื่อนไขของแต่ละเส้น)

ลูกศรแต่ละเส้นกำกับ **เงื่อนไขที่ทำให้เขียน** ไม่ใช่แค่ "เขียนตอนไหน" — ดูได้ว่าแต่ละ
transition เกิดเมื่อไร และมี guard อะไรกันพลาด

```mermaid
flowchart TB
    subgraph PHASE1["เฟส 1: ส่งการ์ด (send_card)"]
        A1["clone ODS -> approval_snapshot"]
        A2["register_send"]
    end

    subgraph PHASE2["เฟส 2: คนกด (callback_app)"]
        B1["Approve / Reject"]
    end

    subgraph PHASE3["เฟส 3: merge วันที่ 1 (scan_unified)"]
        C1["merge_one เข้า non_sap_target"]
        C2["snapshot -> NON_SAP_yyyyMM"]
    end

    subgraph DAILY["งานรายวัน"]
        D1["expire (หมดอายุ)"]
        D2["escalate (ส่งต่อ admin)"]
    end

    A2 -->|"INSERT ใหม่ = PENDING v1, action=SENT<br/>· resend: UPDATE ทับ v+1, resend_count+1, action=RESEND,<br/>ล้าง responded/escalated/load · waiting=ผู้รับการ์ด"| ST[("approval_status<br/>ทับของเก่า<br/>1 แถว/การ์ด")]
    B1 -->|"UPDATE แบบมีเงื่อนไข -> APPROVED/REJECTED<br/>WHERE status=PENDING AND card_version ตรง<br/>(เช็ค rowcount กัน race/stale card)"| ST
    B1 -->|"INSERT 1 event (idempotent ด้วย event_id)<br/>claim->PROCESSING ·กดซ้ำ=DUPLICATE_IGNORED<br/>complete->COMPLETED / fail->FAILED"| AL[("approval_log<br/>append-only<br/>ทุก callback")]
    C1 -->|"UPDATE ทับ: load_status=LOADED/SUPERSEDED/FAILED<br/>(เลือก APPROVED ล่าสุด/คู่ source·company)"| ST
    C1 -->|"INSERT 1 แถว/merge (ins/upd/del/nochange)"| SL[("scan_load_log<br/>append-only<br/>ทุก merge/closure/snapshot")]
    C2 -->|"INSERT append: SNAPSHOT_*"| SL
    D1 -->|"หมดอายุ (now>=expires) และยัง PENDING<br/>· ก่อนวันที่ 1 เดือนถัดไป: EXPIRED แล้ว resend v+1<br/>· ถึง/เลยวันที่ 1 (lapse): EXPIRED ค้าง ไม่ resend"| ST
    D2 -->|"ใกล้วันที่ 1 + ยัง PENDING + ยังไม่ escalate<br/>UPDATE escalated_at (atomic) แล้วส่ง admin v+1"| ST

    ST -.->|"สรุป freshness"| OPS[("ops.source_load_status<br/>ทับ 1 แถว/คู่<br/>สถานะล่าสุด")]
    C1 -.->|"UPDATE ทับ freshness"| OPS

    SCH["scheduler/run_monthly_*.ps1<br/>run_daily_*.ps1"] -->|"เขียนไฟล์ stdout/stderr + exit code"| FILE[/"scheduler/logs/*.log<br/>ไฟล์บนดิสก์<br/>1 ไฟล์/การรัน"/]
    SCH --> PHASE3
    SCH --> DAILY

    classDef overwrite fill:#ffe0e0,stroke:#c0392b,color:#000
    classDef append fill:#e0ffe0,stroke:#27ae60,color:#000
    classDef file fill:#e0e8ff,stroke:#2c3e9e,color:#000
    class ST,OPS overwrite
    class AL,SL append
    class FILE file
```

วิธีอ่าน (แยกสีตามพฤติกรรม):
- 🔴 **แดง = ทับของเก่า** (`approval_status`, `ops.source_load_status`) — ทุกลูกศรเป็น `UPDATE` ทับแถวเดิม เก็บแค่ค่าล่าสุด
- 🟢 **เขียว = append ไม่ทับ** (`approval_log`, `scan_load_log`) — ทุกลูกศรเป็น `INSERT` แถวใหม่ สะสมประวัติครบ
- 🔵 **ฟ้า = ไฟล์บนดิสก์** (`scheduler/logs/*.log`) — คนละชั้นกับ DB เขียน stdout/stderr ของ process

---

## ลอจิก callback (เฟส "คนกด") — ละเอียดสุด เพราะเขียน 2 log พร้อมกัน

callback เป็นจุดที่ลอจิกซับซ้อนที่สุด: ต้องกันกดซ้ำ, เช็กสิทธิ์ผู้กด, ประทับสถานะแบบ
atomic, และปิด audit — ตามลำดับนี้ (ถ้าขั้นไหนไม่ผ่าน จะไม่ไปขั้นถัดไป)

```mermaid
sequenceDiagram
    participant PA as Power Automate
    participant CB as callback_app
    participant AL as approval_log
    participant ST as approval_status

    PA->>CB: POST /approval/callback (decision, event_id, responder, cycle, v)
    CB->>CB: auth (Bearer) + validate payload
    CB->>CB: resolve role: เทียบผู้กดกับ owner/admin ใน routing_rule
    Note over CB: ไม่ตรงทั้ง owner/admin -> UNAUTHORIZED_RESPONDER (ไม่เขียนอะไร)
    CB->>AL: claim(event_id)
    Note over AL: ซ้ำ (PROCESSING/COMPLETED) -> DUPLICATE_IGNORED
    AL-->>CB: claimed (INSERT PROCESSING)
    CB->>ST: mark_decision (WHERE status=PENDING AND v ตรง)
    Note over ST: rowcount=0 -> REJECTED_STAMP<br/>(STALE_CARD / NOT_PENDING / EXPIRED)<br/>-> ปิด audit COMPLETED กันค้าง
    ST-->>CB: APPLIED
    CB->>AL: complete() -> COMPLETED
    Note over AL: ถ้า complete พัง -> fail() = FAILED + error
    CB-->>PA: COMPLETED
```

ประเด็นลอจิกที่ต้องรู้:
- **idempotency อยู่ที่ `approval_log` ไม่ใช่ status** — `claim()` ใช้ `event_id` เป็นกุญแจ
  กดซ้ำ/PA ยิงซ้ำ event เดิม = `DUPLICATE_IGNORED` ไม่ประทับสถานะซ้ำ
- **claim ก่อน stamp เสมอ** — จอง event ไว้ก่อน ถ้า stamp ไม่ผ่าน (การ์ด stale/หมดอายุ)
  ก็ปิด audit เป็น COMPLETED กันค้างที่ PROCESSING
- **event_id เดิมแต่ข้อมูลต่าง = collision** — `claim()` โยน error (ไม่ใช่ retry)
- **stamp เป็น conditional UPDATE** — เขียนได้เฉพาะถ้ายัง PENDING + card_version ตรง
  เช็ค rowcount กัน race (callback ชน expire/คนอื่นกดก่อน)

---

## ตารางเทียบ

| log | อยู่ที่ | 1 แถว/ไฟล์ = | ตอบคำถาม | ทับ/append | guard หลัก |
|---|---|---|---|---|---|
| `approval.approval_status` | DB | 1 การ์ด | ตอนนี้การ์ดสถานะอะไร | **ทับ** | conditional UPDATE + เช็ค rowcount (status+card_version) |
| `approval.approval_log` | DB | 1 callback | ใครกด approve/reject เมื่อไหร่ | append | idempotency ด้วย `event_id` (claim/complete/fail) |
| `approval.scan_load_log` | DB | 1 การ merge/closure/snapshot | merge อะไรเข้า target | append | 1 แถว/ครั้งที่แตะ target |
| `ops.source_load_status` | DB | 1 (source, company) | source นี้สด/ค้างไหม | **ทับ** | upsert ต่อคู่ source·company |
| `scheduler/logs/*.log` | ไฟล์ | 1 การรัน job | job รันผ่าน/ล้ม | ไฟล์ใหม่ต่อการรัน | exit code ต่อการรัน |

---

## ประเด็นสำคัญ

1. **เฟส "คนกด" เขียน 2 ที่พร้อมกัน** — Approve/Reject ทั้ง `UPDATE` ทับสถานะใน
   `approval_status` และ `INSERT` event ลง `approval_log`. สถานะล่าสุดได้จากตัวทับ
   ประวัติได้จากตัว append — ทำงานคู่กัน (ลำดับและ guard ดู sequence diagram ด้านบน)

2. **expire มีเส้นตัดรายเดือน (lapse)** — `expire` รันทุกวัน: การ์ด PENDING ที่หมดอายุ
   24 ชม. จะถูก `UPDATE` เป็น EXPIRED แล้ว resend ใบใหม่ (v+1) กลับเป็น PENDING ทันที —
   EXPIRED จึงเป็นสถานะชั่วคราวเสี้ยววินาที แทบไม่ค้าง. **ยกเว้น** เมื่อถึง/เลย
   **วันที่ 1 ของเดือนถัดจาก cycle** (เช่น cycle `2026-11` -> cutoff `2026-12-01`):
   การ์ดตกรอบโหลดแล้ว จึงคง EXPIRED ค้างไว้ **ไม่ resend** (= lapse). **EXPIRED ที่ค้าง
   = สัญญาณว่า source ไม่ถูกตัดสินใจทั้งรอบ** ต้องตามแก้ — `run/status.ps1` ไฮไลต์ให้เห็น
   ด้านบนสุด. การ์ด lapse ยัง resubmit ด้วยมือได้ (EXPIRED อยู่ใน `_RESUBMITTABLE`)

3. **expire/escalate เขียน status ที่เดียว (จุดอ่อน audit)** — `expire`/`escalate` ชี้เข้า
   `approval_status` อย่างเดียว ไม่เขียน `approval_log`. พอ resend มาทับ (ล้าง
   `responded_at`, `escalated_at` เป็น NULL) ประวัติหมดอายุ/escalate หายจริง.
   ข้อยกเว้นที่ช่วยไว้: การ์ด lapse ไม่ resend ต่อ จึงค้างเป็น EXPIRED ให้เห็น
   (ไม่ถูกทับหาย) — ต่างจาก EXPIRED ระหว่างเดือนที่โดน resend ทับทันที

4. **`scan_load_log` รับ 3 แหล่ง** — merge, closure, snapshot เขียนลงตัวเดียวกันหมด
   เป็น log ที่ปริมาณเยอะสุด

5. **idempotency = `approval_log` เท่านั้น** — การกันประมวลซ้ำผูกกับ `event_id` ใน
   `approval_log` (claim/complete/fail) ไม่ใช่ที่ `approval_status`

6. **scheduler เป็นชั้นนอกสุด** — เป็นตัว trigger เฟส 3 กับงานรายวัน แล้วบันทึกผล
   ระดับ process ลงไฟล์ ไม่เกี่ยวกับ log ข้อมูลใน DB

---

## ทำไมต้องแยก (ไม่รวมเป็น log เดียว)

`approval_status` ออกแบบเป็น **state machine** (ตอบ "ตอนนี้สถานะอะไร") จึงทับของเก่า
เพื่อให้ query เร็ว, PK `(cycle_id, request_id)` เป็น 1 แถว/การ์ด, และกัน race ได้ด้วย
conditional UPDATE + เช็ค rowcount (เขียนทับได้เฉพาะถ้ายัง PENDING + card_version ตรง)

ผลคือมันเก็บประวัติไม่ได้ จึงต้องมี **append-only log แยก** (`approval_log`) มารับหน้าที่
เก็บประวัติการกด — เป็นแพตเทิร์นมาตรฐาน: current-state table + audit log แยกกัน
แต่ละตัวทำสิ่งที่ตัวเองเก่ง

> ดูประวัติเต็มของ request เดียว (รวม 3 ตาราง): `py run/_show_request.py <request_id> [cycle_id]`
