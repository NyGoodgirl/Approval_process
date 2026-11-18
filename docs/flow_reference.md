# Flow Reference — การทำงานของแต่ละ flow

เอกสารนี้สรุป **ทุก flow ในระบบ approval**: แต่ละ flow ทำอะไร, ถูก trigger ยังไง,
รันไฟล์ไหน, แตะตารางไหน, และจบด้วยสถานะอะไร อิงจากโค้ดจริงใน `src/`

> ตารางที่เกี่ยวข้อง: `approval_status` (สถานะการ์ด), `approval_log` (ประวัติการกด),
> `scan_load_log` (ประวัติ merge), `non_sap_target` (ข้อมูลปลายทาง)
> รายละเอียด log ดู `docs/log_logic_detail.md` · flow chart ดู `docs/log_flow.md`

---

## ภาพรวม — flow ทั้งหมด

| # | Flow | trigger | ไฟล์หลัก | auto/manual |
|---|---|---|---|---|
| 1 | ส่งการ์ด | Task Scheduler วันที่ 25 (`send_monthly.py`) หรือคนสั่ง | `send_card.py` | auto + manual |
| 2 | รับผลอนุมัติ (callback) | คนกดใน Teams → Power Automate | `callback_app.py` | auto (event) |
| 3 | merge วันที่ 1 | Task Scheduler (วันที่ 1) | `scan_unified.py` | auto |
| 4 | expire + resend | Task Scheduler (รายวัน) | `expire_and_resend.py` | auto |
| 5 | escalate ให้ admin | Task Scheduler (รายวัน) | `escalate_to_admin.py` | auto |
| 6 | retention (ลบ log เก่า) | Task Scheduler (รายวัน) | `retention_purge.py` | auto |
| 7 | manual resend (PENDING) | user สั่ง | `run/_manual_resend.py` | manual |
| 8 | resubmit (REJECTED/EXPIRED) | user สั่ง | `approval_store.resubmit` *(ยังไม่มี entry point)* | manual |

---

## Flow 1 — ส่งการ์ด (send_card)

**ทำอะไร:** ถ่าย snapshot ข้อมูล ODS แล้วส่งการ์ดขออนุมัติให้ owner

**trigger:** คน/ระบบสั่ง `send_card` (manual)

**ขั้นตอน:**
1. `resolve_card_context` — หา approver + target จาก `routing_rule` / `source_registry`
2. สร้าง `event_id` ใหม่ (uuid)
3. ถ่าย snapshot ข้อมูล ODS → `approval_snapshot_header` + `approval_snapshot`
4. ปั้นการ์ด (`card_builder`) + ยิง Power Automate (`pa_client`)
5. `register_send` → บันทึกลง `approval_status`

**ผลลัพธ์:** `approval_status` ได้แถวใหม่ `status=PENDING, card_version=1, action=SENT, waiting=<approver>`

**รัน:** `py src/send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11`
หรือ `run/send.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-11`

---

## Flow 2 — รับผลอนุมัติ (callback_app)

**ทำอะไร:** รับ Approve/Reject จาก Power Automate แล้วประทับสถานะ

**trigger:** คนกดปุ่มใน Teams → Power Automate ยิง `POST /approval/callback` (auto, เรียลไทม์)

**ขั้นตอน (ตามลำดับ, ถ้าขั้นไหนไม่ผ่านจะหยุด):**
1. auth (Bearer token) + validate payload
2. resolve role — เทียบผู้กดกับ owner/admin ใน `routing_rule`
   - ไม่ตรงทั้งคู่ → `UNAUTHORIZED_RESPONDER`
3. `claim(event_id)` — กันกดซ้ำ (idempotency)
   - ซ้ำ → `DUPLICATE_IGNORED`
4. `mark_decision` — conditional UPDATE ประทับ APPROVED/REJECTED
   - การ์ด stale/หมดอายุ → `REJECTED_STAMP` (ปิด audit กันค้าง)
5. `complete()` — ปิด event เป็น COMPLETED

**ผลลัพธ์:**
- `approval_status.status` → APPROVED / REJECTED (`action=RESPONDED`, `waiting` → NULL)
- `approval_log` → 1 event (COMPLETED) พร้อม responder_role, acted_on_behalf_of

**รัน:** เปิด server ค้าง `run/callback.ps1` (production: deploy เป็น service)

---

## Flow 3 — merge วันที่ 1 (scan_unified)

**ทำอะไร:** หยิบการ์ด APPROVED → merge เข้า target → ปิดบริษัทที่ถึงรอบ → snapshot

**trigger:** Windows Task Scheduler วันที่ 1 ของเดือน 03:00 (auto)

**ขั้นตอน:**
1. `_list_loadable` — สแกน `approval_status` หา APPROVED ที่ยังไม่ LOADED
   (คู่ซ้ำ → เลือกใบล่าสุด, ที่เหลือ SUPERSEDED)
2. loop `merge_one` — validate snapshot + DQ + threshold → merge เข้า `non_sap_target`
3. `run_closures` — ปิดบริษัทที่มี `closed_from_cycle <= cycle` (result CLOSED)
4. `snapshot_unified` — ถ้าไม่มี fail → freeze เป็น `NON_SAP_<yyyyMM>`

**ผลลัพธ์:**
- `non_sap_target` เปลี่ยน (insert/update/delete)
- `approval_status.load_status` → LOADED/SUPERSEDED/FAILED/SKIPPED_EMPTY_SOURCE
- `scan_load_log` → 1 แถวต่อ merge/closure/snapshot

**รัน:** `scheduler/run_monthly_unified.ps1` หรือ `run/unified.ps1`

---

## Flow 4 — expire + resend (expire_and_resend)

**ทำอะไร:** การ์ด PENDING ที่หมดอายุ → EXPIRED → resend ใบใหม่ให้ owner

**trigger:** Task Scheduler รายวัน 06:00 (auto)

**ขั้นตอน:**
1. วนการ์ด PENDING ทุกใบ
2. ถ้า `now >= expires_at` → `mark_expired` (atomic) → EXPIRED
3. เช็กเส้นตัดรายเดือน:
   - ยังไม่ถึงวันที่ 1 ของเดือนถัดไป → `send_card(v+1)` → กลับเป็น PENDING v+1
   - เลยวันที่ 1 แล้ว (lapse) → คง EXPIRED ไว้ **ไม่ resend**

**ผลลัพธ์:**
- ปกติ: EXPIRED ชั่วคราว → PENDING v+1 (resend_count +1, `action=RESEND`)
- lapse: EXPIRED ค้าง (`action=EXPIRED`, `waiting` = NULL — สัญญาณว่า source ตกรอบ)

**รัน:** `scheduler/run_daily_expire.ps1` หรือ `py src/expire_and_resend.py`

---

## Flow 5 — escalate ให้ admin (escalate_to_admin)

**ทำอะไร:** owner ยังไม่กดใกล้ deadline → ส่งการ์ดเพิ่มให้ admin ช่วยกด

**trigger:** Task Scheduler รายวัน 07:00 (job self-gate: ทำเฉพาะใกล้วันที่ 1)

**ขั้นตอน:**
1. เช็กหน้าต่างเวลา — เฉพาะ `lead_days` วันก่อนวันที่ 1 (default 1)
2. หา PENDING ที่ยังไม่ escalate (`escalated_at IS NULL`)
3. ต้องมี `admin_upn` ใน routing_rule ไม่งั้นข้าม
4. `mark_escalated` (atomic) — ประทับ `escalated_at` (status ยัง PENDING)
5. `send_card(v+1, escalate_to_admin=True)` — ส่งการ์ดให้ admin

**ผลลัพธ์:**
- `approval_status`: `escalated_at` ถูกประทับ, card_version +1, **status ยัง PENDING**,
  `waiting` = admin, `action=RESEND`
- owner ไม่เสียสิทธิ์ — admin เป็นผู้กดคนที่ 2, ใครกดก่อนชนะ

**รัน:** `scheduler/run_daily_escalate.ps1` หรือ `py src/escalate_to_admin.py --force`

---

## Flow 6 — retention (retention_purge)

**ทำอะไร:** ลบแถวเก่าของ append-only log ให้เหลือ ≤ 1 ปี

**trigger:** Task Scheduler รายวัน 04:00 (auto, หลัง unified)

**ขั้นตอน:**
1. cutoff = now (เวลาไทย) − `RETENTION_DAYS` (default 365, floor 30)
2. batched delete (TOP N loop) — `scan_load_log` (finished_at) + `approval_log` (received_at)
3. snapshot (`approval_snapshot_header` + `approval_snapshot`, anchor = captured_at) ลบ **ตาม lifecycle**:
   เฉพาะคำขอที่จบแล้ว (REJECTED / EXPIRED หรือ APPROVED + LOADED) และเก่ากว่า cutoff — คำขอที่ยัง
   PENDING หรือ APPROVED แต่ยังไม่ LOADED ถูกเก็บไว้เพราะ merge ยังต้องใช้
4. **ไม่แตะ** `approval_status` / `non_sap_target` (state ที่ยังมีชีวิต)

**ผลลัพธ์:** log 2 ตารางเหลือเฉพาะ 365 วันล่าสุด และ snapshot ของคำขอที่จบแล้วถูกล้างตามอายุ

**รัน:** `scheduler/run_daily_retention.ps1` หรือ `run/retention.ps1` (มี `-DryRun`)

---

## Flow 7 — manual resend (การ์ด PENDING)  *(prototype)*

**ทำอะไร:** ส่งการ์ด PENDING ซ้ำด้วยมือ (owner ไม่ได้รับ / การ์ดหาย)

**trigger:** user สั่งเอง (manual)

**ใช้เมื่อ:** การ์ด **ยัง PENDING** — ต่างจาก resubmit ที่ใช้กับการ์ดที่จบแล้ว

**ขั้นตอน:**
1. `bump_for_manual_resend` — conditional UPDATE guard บน status=PENDING + card_version ตรง
   - ไม่ PENDING → `NOT_PENDING` / version ไม่ตรง → `STALE_CARD` (ปฏิเสธ ไม่ทำอะไร)
2. `send_card(v+1)` — ส่งการ์ดใบใหม่ (event_id ใหม่)

**ผลลัพธ์:** PENDING v+1, ใบเก่ากลายเป็น stale

**รัน:** `py run/_manual_resend.py --cycle 2026-11 --request HR_POSITION:1000`

> ⚠️ ยังเป็น prototype: ยังไม่เขียน `approval_log` (ไม่มี audit), ไม่จำกัดสิทธิ์,
> ไม่มี cooldown, ยังไม่ทดสอบ DB จริง — ดู bug ที่รู้แล้วใน §หมายเหตุ

---

## Flow 8 — resubmit (การ์ด REJECTED/EXPIRED)  *(ยังไม่มี entry point)*

**ทำอะไร:** ปลุกการ์ดที่จบไม่สำเร็จ (REJECTED/EXPIRED) ส่งใหม่

**ใช้เมื่อ:** การ์ด **REJECTED หรือ EXPIRED** (จบแล้ว) — ต่างจาก resend ที่ใช้กับ PENDING

**ขั้นตอน (`approval_store.resubmit`):**
1. `can_resubmit` — ต้องเป็น REJECTED/EXPIRED (`_RESUBMITTABLE`) ไม่งั้น `NOT_RESUBMITTABLE`
2. 2 โหมด:
   - cycle เดิม → UPDATE แถวเดิมเป็น PENDING v+1
   - cycle ใหม่ → มาร์คแถวเก่า "resubmitted" + สร้างแถวใหม่ v1

**ผลลัพธ์:** PENDING v+1 (cycle เดิม) หรือ PENDING v1 (cycle ใหม่)

> ⚠️ **ยังไม่มีไฟล์ไหนเรียก `resubmit`** นอกจาก test — ต้องสร้าง CLI/endpoint ก่อน
> ถึงจะสั่งจริงได้

---

## Resend vs Resubmit — ใช้ตัวไหน

| | **Resend** (Flow 7) | **Resubmit** (Flow 8) |
|---|---|---|
| การ์ดสถานะ | **PENDING** (ยังรอ) | **REJECTED / EXPIRED** (จบแล้ว) |
| เหตุผล | การ์ดยังมีชีวิต แค่ส่งใบใหม่ | การ์ดตายแล้ว ปลุกใหม่ |
| ผลลัพธ์ | PENDING v+1 + event_id ใหม่ | PENDING v+1 + event_id ใหม่ |
| ใช้ผิดตัว | resubmit กับ PENDING → `NOT_RESUBMITTABLE` | resend กับ REJECTED → `NOT_PENDING` |

**กฎง่าย:** ดูสถานะการ์ด → PENDING ใช้ Resend / REJECTED-EXPIRED ใช้ Resubmit

---

## หมายเหตุ — สถานะความพร้อมของ flow (ณ ตอนนี้)

| Flow | พร้อมใช้จริงไหม |
|---|---|
| 1-6 | ✅ พร้อม (มี flow + scheduler/wrapper ครบ) |
| 7 manual resend | 🟡 prototype — มี `.py` แต่ยังไม่มี .ps1, ขาด audit/authz/cooldown, ยังไม่ทดสอบ DB |
| 8 resubmit | 🔴 มี logic ใน store แต่ **ไม่มี entry point** — สั่งจริงไม่ได้ ต้องทำ CLI/endpoint ก่อน |

ทุกค่าเวลาในระบบเก็บเป็น **เวลาไทย (ICT = UTC+7)** — คอลัมน์ชื่อ `*_at` (ไม่มี suffix `_utc`),
ฝั่ง SQL ใช้ `DATEADD(HOUR, 7, SYSUTCDATETIME())`, ฝั่ง Python ใช้ `datetime.now(ICT)`;
timestamp ที่มี offset (เช่น `+07:00` หรือ `Z`) ถูกแปลงเป็น ICT ก่อนเก็บ
(mock data ใน tests ใช้ helper `scripts/_ict.py`)
