# Flow Reference — การทำงานของแต่ละ flow

เอกสารนี้สรุป **ทุก flow ในระบบ approval**: trigger, ไฟล์ที่รัน, ลำดับขั้น, ตารางที่แตะ และผลลัพธ์
อิงโค้ดจริงใน `src/` (ตรวจแล้ว) ใช้เขียน test case ได้

> ตารางที่เกี่ยวข้อง: `approval.approval_status` (สถานะการ์ด), `approval.approval_log` (ประวัติการกด/idempotency),
> `approval.scan_load_log` (ประวัติ merge/closure/snapshot), `approval.approval_snapshot_header` + `approval_snapshot_<non_sap|sap>`
> (ภาพข้อมูลตอนส่งการ์ด), `dbo.non_sap_target` / `dbo.sap_target` (ปลายทาง, WIDE), `ops.source_load_status` (freshness)
> รายละเอียด log ดู `docs/log_logic_detail.md` · flow chart ดู `docs/log_flow.md` · โครงสร้างตาราง ดู `docs/wide_layout.md`

**รอบ (cycle) `YYYY-MM`** = เดือนที่ส่งการ์ด (ส่งวันที่ 25 ของเดือนนั้น). การโหลดเข้า target ทำวันที่ 1 ของ **เดือนถัดไป**
โดยสั่ง `scan_unified.py --cycle <cycle ของการ์ด>` (เช่น การ์ดรอบ `2026-11` โหลดวันที่ `2026-12-01`)
เวลาทุกค่าใน DB เป็น **เวลาไทย (ICT, UTC+7)**: ฝั่ง SQL ใช้ `DATEADD(HOUR, 7, SYSUTCDATETIME())`, ฝั่ง Python ใช้ `datetime.now(ICT)`
ค่าที่มี offset (`+07:00`, `Z`) ถูกแปลงเป็น ICT ก่อนเก็บ

---

## ภาพรวม — flow ทั้งหมด

| # | Flow | trigger / เวลา | ไฟล์หลัก | auto/manual |
|---|---|---|---|---|
| 0 | sync ผู้อนุมัติจาก SharePoint List | รายวัน 05:30 (`ApprovalSyncConfigDaily`) | `sync_routing_from_sharepoint.py` | auto |
| 1 | ส่งการ์ดใบแรกของรอบ | วันที่ 25 06:30 (`ApprovalSendMonthly`) | `send_monthly.py` → `send_card.py` | auto + manual |
| 2 | รับผลอนุมัติ (callback) | คนกดการ์ด → Power Automate POST | `callback_app.py` | auto (event) |
| 3 | expire + resend | รายวัน 06:00 (`ApprovalExpireResendDaily`) | `expire_and_resend.py` | auto |
| 4 | escalate ให้ admin | **เลิกใช้ (legacy)** ไม่มี task ตั้งเวลา | `escalate_to_admin.py` | manual เท่านั้น |
| 5 | merge วันที่ 1 + ปิดบริษัท + snapshot รายเดือน | วันที่ 1 03:00 (`ApprovalUnifiedMonthly`) | `scan_unified.py` | auto |
| 6 | retention (ลบ log/snapshot เก่า) | รายวัน 04:00 (`ApprovalRetentionDaily`) | `retention_purge.py` | auto |
| 7 | manual resend (การ์ด PENDING) | คนสั่ง | `run/_manual_resend.py` | manual |
| 8 | resubmit (REJECTED/EXPIRED/LAPSED) | ผู้ดูแลสั่งเอง (ไม่ auto) | `resubmit_card.py` → `send_card.py` | manual |

Task ที่เลิกใช้: `ApprovalEscalateAdminDaily` (Flow 4) และ `ApprovalScanLoadMonthly` (`scan_load.py` → `hr_position_target`) — `register_tasks.ps1` ถอนทั้งสองถ้ามี; ดู "Legacy" ท้ายเอกสาร

---

## Flow 0 — sync ผู้อนุมัติ (sync_routing_from_sharepoint)

อ่าน SharePoint List `Approver Config` (1 แถว = 1 บริษัท) → ตรวจ → หา/ลงทะเบียน source → upsert `approval.routing_rule`
(+ `routing_rule_history`) → เขียน `SyncStatus` / `SyncMessage` กลับที่แถว. แถวที่ไม่ผ่านจะไม่แตะ `routing_rule`
รายละเอียดกฎและข้อความ ดู `docs/sharepoint_config_list_setup.md`. exit code: 0 ทุกแถวผ่าน, 1 มีแถวถูกปฏิเสธ, 2 ล้มเหลว (เช่น Graph เข้าไม่ได้)

---

## Flow 1 — ส่งการ์ด (send_monthly → send_card)

### 1a. send_monthly (วันที่ 25, cycle = เดือนปัจจุบันตามเวลาไทย หรือ `--cycle`)

เลือก `routing_rule.active = 1` ที่ `source_registry.active = 1` แล้วตัดออกเมื่อ

| เงื่อนไข | ผล |
|---|---|
| `closed_from_cycle` ไม่ว่างและ `<= cycle` | `[SKIP]` ปิดบริษัทแล้ว |
| มีแถว `approval_status` ของ (cycle, source_key, routing_value) แล้ว (สถานะอะไรก็ได้) | `[SKIP]` ส่งรอบนี้ไปแล้ว (รันซ้ำปลอดภัย; การ์ดรุ่นถัดไปเป็นหน้าที่ของ expire/resend) |

ที่เหลือเรียก `send_card` ทีละบริษัท; บริษัทใดล้ม (รวมถึง `SystemExit` จาก config ผิด) → `[FAIL]` แล้วทำตัวถัดไปต่อ.
`--source-key` จำกัดเฉพาะ source, `--dry-run` แสดงแผนเฉยๆ (ไม่เขียน DB). exit code: 0 ปกติ, 1 มีบริษัทส่งไม่สำเร็จ, 2 fatal / cycle รูปแบบผิด

### 1b. send_card (ต่อ 1 บริษัท)

`request_id` = `<source_key>:<routing_value>` เสมอ (ไม่มี option ตั้งเอง) และมี unique index `UX_status_one_card_per_company`
บน (`cycle_id`, `source_key`, `routing_value`) → 1 บริษัท = 1 แถวการ์ดต่อรอบ (resend/resubmit = UPDATE แถวเดิม, `card_version`+1)

ขั้นตอน (ตามลำดับในโค้ด):
1. `resolve_card_context` — ต้องมี `source_registry.active = 1` และ `routing_rule.active = 1` ไม่งั้น `SystemExit("ไม่พบ config ...")`
   ระบบ (SAP/NON_SAP) = `routing_rule.source_system` ถ้าไม่ตั้งใช้ของ source
2. `clone_on_send` — ถ่ายภาพ view `hr.v_*` ของบริษัทนั้นทุกคอลัมน์ลง `approval_snapshot_<non_sap|sap>` + แถวใน `approval_snapshot_header`
   (`row_count`, `captured_at`) ใน transaction เดียวใต้ SNAPSHOT isolation. ก่อนทำจะตรวจว่า view ตรงกับตาราง snapshot/target
   (คอลัมน์ขาด/เกิน → `SystemExit` ก่อนเขียนข้อมูล). ภาพ (cycle, source, company, card_version) เดิมมีแล้ว → `ALREADY_EXISTS` ไม่ทำซ้ำ
3. ยอดบนการ์ด (`record_count`) = `row_count` ของ snapshot (WIDE ไม่มี breakdown ตามสถานะ)
4. export Excel จาก snapshot ขึ้น SharePoint (ดู `docs/sharepoint_export_setup.md`) — ล้มเหลว = `[WARN]` ส่งการ์ดต่อโดยไม่มีปุ่ม View
5. ผู้รับ: **owner เสมอ + admin ถ้ามีใน `routing_rule`** ส่งพร้อมกัน แยก 1 payload = 1 ผู้รับ **คนละ `event_id`** (ใครกดก่อนชนะ)
6. ยิง Power Automate ทีละผู้รับ — ผู้รับคนใดล้มจะ `[WARN]` แต่คนอื่นยังส่ง (ถ้าการ์ดถึงเฉพาะ ADMIN พิมพ์ `[WARN] การ์ดถึงเฉพาะ ADMIN ไม่ถึง OWNER` และแถวยังเป็น `PENDING`); **ถ้าไม่มีใครส่งสำเร็จ** → raise และ **ไม่บันทึก PENDING**
   (snapshot ที่ clone ไปแล้วและไฟล์ Excel ที่ export แล้วยังค้างอยู่; รอบถัดไปของ `send_monthly` เรียก `send_card` อีกครั้ง
   ได้ `ALREADY_EXISTS` กับ snapshot เดิม ไม่ถ่ายภาพใหม่). ถ้าส่งสำเร็จแต่ `register_send` ล้ม พิมพ์ `[CRITICAL]` (การ์ดถึงผู้รับแล้วแต่ไม่มีแถว PENDING)
7. `register_send` — INSERT แถว `PENDING` (`card_version`, `expires_at` = ตอนนี้ + `expiry_hours` (default 24), `action=SENT`,
   `waiting` = UPN ของ owner, `event_id` = ของ **ผู้รับคนแรกที่ PA รับการ์ดจริง** (`--no-send` = คนแรกในรายชื่อ), `sent_to` = บทบาทที่ PA รับจริง `OWNER,ADMIN` / `OWNER` / `ADMIN`; NULL = ไม่ได้ส่ง เช่น `--no-send`). เรียกซ้ำกับแถวเดิม (resend/resubmit) = UPDATE: `card_version`/`event_id`/`sent_to`/`expires_at` ใหม่, `resend_count`+1,
   ล้าง `responded_at`/`responded_by`/`responder_role`/`load_status`/`loaded_at`, `action=RESEND`, ล้าง `escalated_at`
   (`responder_role` ถูกล้างทุกครั้งที่ resend/resubmit แล้ว การ์ด PENDING ใหม่จึงไม่แสดง role ของผู้กดรอบก่อน; ใครกดเก็บไว้ใน `approval_log`)

| flag | พฤติกรรม |
|---|---|
| `--dry-run` / env `DRY_RUN=1` | **plan only** (`plan_send()`): ไม่ clone snapshot ไม่บันทึกการ์ด ไม่ยิง Power Automate ไม่ export. พิมพ์ JSON: `status` (`PLANNED`/`WOULD_FAIL`), ผู้รับ (owner + admin), `source_system`, `target_table`, `source_view`, `rows_in_hr_now` (COUNT จาก view ตอนนี้; ส่งจริงจะ clone อีกครั้ง), `columns_match` (เช็คเดียวกับ `clone_on_send` เพื่อเห็น column ใน `hr` เปลี่ยนก่อนวันที่ 25), `excel_file`, `existing_card` (ถ้ามีการ์ดของรอบนั้นแล้ว = ส่งจริงจะถูกปฏิเสธ พร้อม hint เดิม), `problems`. exit 0 เมื่อ `PLANNED`, 1 เมื่อ `WOULD_FAIL` |
| `--no-send` | ทดสอบ: **ข้ามเฉพาะการยิง Power Automate (และไม่ export)** แต่ **ยัง clone snapshot และบันทึก PENDING จริง** (`sent_to` = NULL) + พิมพ์ `[WARN]`. `send_monthly` จะข้ามบริษัทนั้นของรอบนี้ต่อไป. ล้างด้วย `scripts/_undo_dry_run_card.py <source> <company> <cycle> [--yes]` หรือรอ `expire_and_resend`. ใช้คู่กับ `--dry-run` ไม่ได้. ฟังก์ชัน `send_card(dry_run=True)` ยังมีความหมายเท่ากับ `--no-send` |
| `--export-view` / `--no-export-view` / `SP_EXPORT_ENABLED=0` | บังคับ / ปิด export |
| `--card-version N`, `--expiry-hours H` | ใช้โดย job resend/resubmit (ปกติไม่ตั้งมือ). ไม่มี flag `--escalate-to-admin` แล้ว (ลบออก: การ์ดเฉพาะ admin ทำให้การ์ด owner เป็น `STALE_CARD`); พารามิเตอร์ฟังก์ชัน `escalate_to_admin` ยังอยู่ ใช้เฉพาะ `escalate_to_admin.py` (legacy) |

`send_card` ที่เรียกโดยไม่บอกสถานะเดิม (ส่งครั้งแรก เช่น `send_monthly` หรือ `send_card.py` จากคำสั่ง) **ปฏิเสธถ้ามีการ์ดของ (cycle, company) อยู่แล้ว**
ก่อน clone/export/ยิง Power Automate (ไม่มีการ์ดหลุดถึงผู้รับ) พร้อมบอกว่าควรใช้อะไร: PENDING → รอ `expire_and_resend` / `run/_manual_resend.py`, REJECTED/EXPIRED → `src/resubmit_card.py`, APPROVED → จบแล้ว ห้ามส่งทับ. `register_send` ก็ปฏิเสธซ้อน (`CardExistsError`).
ผู้ที่ส่งซ้ำได้ต้องส่ง `expected_card_version` + `expected_status` (สถานะเดิมที่คาดไว้): `expire_and_resend` (EXPIRED), `resubmit_card` (REJECTED/EXPIRED), `run/_manual_resend.py` (PENDING หลัง bump) — เขียนทับเฉพาะเมื่อแถวยังอยู่สถานะนั้น ไม่งั้น `RaceLostError`

**รัน:** `py src/send_card.py --source-key SAP_0740 --routing-value 0740 --cycle 2026-11` · ทั้งรอบ: `py src/send_monthly.py [--cycle 2026-11] [--dry-run]`

---

## Flow 2 — รับผลอนุมัติ (callback_app)

`POST /approval/callback` (FastAPI) · `GET /health` → `{"status":"ok"}`. payload: `decision`, `event_id`, `cycle_id`, `request_id`,
`card_version`, `responder_email` (บังคับ); `responder_object_id`, `source_key`, `routing_value`, `context_json` (ไม่บังคับ; `context_json` รับแต่ไม่เก็บ)

ลำดับขั้น (หยุดที่ขั้นแรกที่ไม่ผ่าน):

| # | ขั้น | ไม่ผ่าน → |
|---|---|---|
| 1 | auth `Authorization: Bearer <CALLBACK_TOKEN>` (เทียบแบบ constant-time) | token ว่าง + ไม่ตั้ง `CALLBACK_ALLOW_NO_AUTH=1` → HTTP **503** `callback auth not configured` (fail-closed); token ผิด/ไม่มี → HTTP **401** |
| 2 | validate payload: `event_id`/`request_id`/`cycle_id` ตรง `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`; `decision` (ตัวพิมพ์เล็กได้ ถูก upper) ต้อง `APPROVE`/`REJECT`; `responder_email` ≤ 256 ตัวและหน้าตาเป็นอีเมล; `source_key` ≤ 128, `routing_value` ≤ 256, `responder_object_id` ≤ 64 ไม่มี control char; `card_version` ≥ 1 | HTTP **400** `invalid payload: <ExceptionClass>` (field ขาด/ชนิดผิด → HTTP **422** จาก FastAPI ซึ่งเกิด **ก่อนขั้น 1** เพราะ FastAPI ตรวจโครงสร้าง body ก่อนเข้า handler ดังนั้น body ผิดโครงสร้างได้ 422 แม้ไม่มี token) |
| 3 | อ่านแถว `approval_status` ของ (`cycle_id`, `request_id`) — scope (`source_key`/`routing_value`) **มาจากแถวนี้ ไม่เชื่อ payload** | ไม่พบ → `UNAUTHORIZED_RESPONDER` reason `UNKNOWN_REQUEST` |
| 4 | `routing_rule` ที่ **active** ของ scope นั้น | ไม่พบ → `UNAUTHORIZED_RESPONDER` reason `NO_ROUTING_CONFIG` |
| 5 | ผู้กดเป็น owner หรือ admin: ถ้า config มี object id ต้องส่ง `responder_object_id` ตรง (UPN ตรงอย่างเดียวไม่ผ่าน); ถ้า config ไม่มี object id เทียบ UPN ได้เฉพาะเมื่อ `CALLBACK_ALLOW_UPN_FALLBACK=1` (log warning ทุกครั้ง) | ไม่ตรง → `UNAUTHORIZED_RESPONDER` reason `NOT_OWNER_OR_ADMIN` |
| 6 | `approval_log.claim(event_id)` (PK `event_id`) | ดูตารางด้านล่าง |
| 7 | `mark_decision` — UPDATE แบบ atomic เฉพาะ `status=PENDING` + `card_version` ตรง + `expires_at > responded_at` | `REJECTED_STAMP` (ยกเว้น `NOT_PENDING` ที่แถวเก็บคำตัดสินเดียวกันของคนเดียวกันอยู่แล้ว → `COMPLETED` `note=already recorded`) |
| 8 | `complete()` | exception → mark FAILED + HTTP 500 |

`responded_at` = **เวลาของ server ตอนรับ** (ไม่ใช้เวลาจาก payload). ผู้กด `OWNER` → `responder_role=OWNER`;
ผู้กด `ADMIN` → `responder_role=ADMIN` และ `acted_on_behalf_of` = UPN ของ owner

**claim (idempotency)**

| สภาพ `approval_log` ของ `event_id` | ผล |
|---|---|
| ไม่มีแถว | INSERT `PROCESSING` → ไปต่อ |
| มีแถว แต่ `request_id`/`decision`/`responded_by` ต่างจากเดิม | HTTP 400 `event conflict` |
| `COMPLETED` หรือ `IGNORED` | `DUPLICATE_IGNORED` |
| `PROCESSING` อายุ < 300 วินาที | `DUPLICATE_IGNORED` |
| `PROCESSING` อายุ ≥ 300 วินาที (process เดิมตายกลางทาง) | retry เข้ารับช่วง (`retry_count`+1) → ไปต่อ |
| `FAILED` | retry ได้ (`retry_count`+1) → ไปต่อ |
| INSERT ชน PK (สองคำขอพร้อมกัน) | ตัวที่แพ้ได้ `DUPLICATE_IGNORED` |

**ผลลัพธ์ของ endpoint**

| `status` ใน response | เกิดเมื่อ | `approval_status` | `approval_log` |
|---|---|---|---|
| `COMPLETED` | `mark_decision` = `APPLIED` | `APPROVED`/`REJECTED`, `responded_by/at`, `responder_role`, `action=RESPONDED`, `waiting=NULL` | `COMPLETED` |
| `DUPLICATE_IGNORED` | claim ไม่ผ่านตามตารางบน | ไม่เปลี่ยน | ไม่เพิ่มแถว |
| `UNAUTHORIZED_RESPONDER` (`UNKNOWN_REQUEST` / `NO_ROUTING_CONFIG` / `NOT_OWNER_OR_ADMIN`) | ขั้น 3-5 | ไม่เปลี่ยน | **ไม่มีแถว** (ปฏิเสธก่อน claim; มีแต่ log warning ไม่ใส่อีเมลผู้กด) |
| `COMPLETED` + `"note": "already recorded"` | ขั้น 7 ได้ `NOT_PENDING` แต่แถวการ์ดเก็บคำตัดสินนี้อยู่แล้วพอดี (`APPROVED` สำหรับ APPROVE / `REJECTED` สำหรับ REJECT), `card_version` เดียวกัน, `responded_by` เดียวกัน (ไม่สนตัวพิมพ์), `responder_role` เดียวกัน — กรณีรอบก่อน stamp ผ่านแต่ `complete()` ล้ม (HTTP 500) แล้ว PA retry | ไม่เปลี่ยน (ถูกบันทึกไว้แล้ว) | ปิดแถวเป็น `COMPLETED` |
| `REJECTED_STAMP` (`reason` = `NOT_PENDING` / `STALE_CARD` / `EXPIRED`) | ขั้น 7 (รวมคนอื่น/คำตัดสินอื่น/card_version อื่นที่กดทีหลัง) | ไม่เปลี่ยน | **`IGNORED`** โดยเก็บ reason ใน `error_type` |

`mark_decision` ตรวจตามลำดับ: ไม่พบแถวหรือ `card_version` ไม่ใช่ใบล่าสุด → `STALE_CARD`; status ไม่ใช่ PENDING → `NOT_PENDING`;
`responded_at >= expires_at` → `EXPIRED` (การ์ดเลย `expires_at` แต่ job ยังไม่ sweep ก็ถูกปฏิเสธ). ค่า `processing_status`: `PROCESSING`, `COMPLETED`, `FAILED`, `IGNORED`
(ดู `sql/migrate_approval_log_ignored.sql`). สถานะ `approval_status.status`: `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED` (ไม่มี cancel)

คนที่กดทีหลังเมื่ออีกคนตัดสินแล้ว → `REJECTED_STAMP`/`NOT_PENDING` (log `IGNORED`); คนเดิมที่ PA ส่งซ้ำหลังคำตัดสินถูกบันทึกแล้ว → `COMPLETED` (`already recorded`). การ์ดรุ่นเก่าหลัง resend/resubmit → `REJECTED_STAMP`/`STALE_CARD`

**รัน:** `run/callback.ps1` (Windows) หรือ `uvicorn callback_app:app --app-dir src --host 0.0.0.0 --port 8080`; ต้อง expose ให้ Power Automate เรียกได้ (ดู `docs/callback_tunnel_setup.md`)

---

## Flow 3 — expire + resend (expire_and_resend)

**trigger:** รายวัน 06:00 · `py src/expire_and_resend.py [--dry-run | --no-send] [--now ISO] [--expiry-hours H] [--source-key S]`

ขั้นตอนต่อการ์ด `PENDING` ทุกใบ (`list_pending`, กรอง `--source-key` ได้):
1. `expires_at` ว่าง → ข้าม; `now < expires_at` → ข้าม (ยังไม่ถึงกำหนด)
2. `mark_expired` (atomic: ต้องยัง PENDING + `card_version` เดิม) → `EXPIRED`, `waiting=NULL`, `action=EXPIRED`; ถ้าถูกเปลี่ยนไปก่อน → นับ `skipped_race` ไม่ resend
3. เส้นตัดรายเดือน: ถ้า `now >= วันที่ 1 ของเดือนถัดจาก cycle เวลา 00:00 ICT` (cycle `2026-11` → `2026-12-01 00:00+07`) → **LAPSED** = คง `EXPIRED` ไว้ **ไม่ resend** (ณ เวลาตัดพอดีนับเป็น lapse)
   - cycle ที่ไม่ใช่ `YYYY-MM` → ไม่ lapse (resend)
4. ก่อนเส้นตัด → `send_card(card_version+1)` ผ่านเส้นทางเดียวกับส่งครั้งแรก (clone snapshot ใหม่ของ cv ใหม่, export ทับไฟล์เดิม, ส่ง owner + admin คนละ `event_id`) โดยมี guard `expected_card_version` + `expected_status=EXPIRED`
   → ถ้าแถวถูกเปลี่ยนแทรก = `RaceLostError` นับ `skipped_race`
5. resend ล้ม (config ผิด, rule ถูกปิด, PA ล้ม ฯลฯ): บันทึก `errors` แล้วไปใบถัดไป — **แถวค้าง `EXPIRED`** และรอบวันถัดไปจะไม่หยิบอีก (ไม่ใช่ PENDING, ไม่ retry อัตโนมัติ) ต้องจัดการเอง:
   แต่ละรายการใน `errors` มี `card_left: "EXPIRED"` และ `fix` = `py src/resubmit_card.py --source-key K --routing-value C --cycle Y` แก้สาเหตุก่อนแล้วรันคำสั่งนั้น
   **exit code:** 0 ไม่มี error (`skipped_race` ไม่นับ) · 1 มี resend ล้มอย่างน้อย 1 ใบ (`run_daily_expire.ps1` พิมพ์ `Write-Warning`)

| flag | พฤติกรรม |
|---|---|
| `--dry-run` / `DRY_RUN=1` | **plan only**: พิมพ์ `[PLAN]` ว่าใบไหนจะ EXPIRE / EXPIRE+resend (ข้ามเดือนจะไม่ resend); **ไม่เขียน DB ไม่ส่งอะไร** |
| `--no-send` | ทำกับ DB จริง (EXPIRED + clone snapshot ใหม่ + บันทึกการ์ดใหม่) แต่เรียก `send_card(dry_run=True)` จึง **ไม่ยิง Power Automate และไม่ export Excel** — ใช้ทดสอบเท่านั้น (ใบเก่าใช้ไม่ได้ ใบใหม่ไม่ถึงผู้อนุมัติ) |
| `--now ISO` | จำลองเวลาอื่น; ค่าไม่มี offset ตีความเป็น ICT |

**ผลลัพธ์:** ปกติ `EXPIRED` ชั่วคราว → `PENDING` v+1 (`resend_count`+1, `action=RESEND`, `waiting`=owner). lapse: `EXPIRED` ค้าง (`action=EXPIRED`, `waiting=NULL`)
= สัญญาณว่า source นั้นไม่ถูก action ทั้งรอบ. สรุป JSON มี `checked/expired/resent/lapsed/skipped_not_due/skipped_race/errors`

---

## Flow 4 — escalate ให้ admin (escalate_to_admin) — เลิกใช้ (legacy)
**สถานะ:** ไม่มี task ตั้งเวลาแล้ว (`register_tasks.ps1` ถอน `ApprovalEscalateAdminDaily` ถ้ามี). `src/escalate_to_admin.py` และ `scheduler/run_daily_escalate.ps1` เก็บไว้ใช้มือเท่านั้น.
**เหตุผล:** การ์ดทุกใบ (ใบแรกวันที่ 25 และทุกใบที่ `expire_and_resend` ส่งซ้ำรายวัน) ส่งถึง owner และ admin พร้อมกันอยู่แล้ว. ส่วน escalate ส่ง `card_version`+1 ให้ admin คนเดียว ทำให้การ์ดใบเดิมของ owner เป็น `STALE_CARD`.
คอลัมน์ `approval_status.escalated_at` ยังอยู่ใน schema แต่ไม่มี job ตั้งเวลาเขียนแล้ว.
**ต้องใส่ `--i-know-this-is-legacy` ถึงจะทำงานจริง** ไม่งั้นพิมพ์ `REFUSED` และ exit 2 (`--dry-run` ใช้ได้โดยไม่ต้องใส่ flag). `scheduler/run_daily_escalate.ps1` จึงถูกปฏิเสธเช่นกัน ยกเว้นรันด้วย `-DryRun`.
พฤติกรรมเดิมถ้ารันมือ: `py src/escalate_to_admin.py --i-know-this-is-legacy [--dry-run | --no-send] [--now ISO] [--lead-days N] [--force] [--source-key S]` ทำเฉพาะในหน้าต่างเวลา (วันสุดท้ายของเดือนเมื่อ `ESCALATE_LEAD_DAYS=1`; `--force` ข้าม) กับ `PENDING` ที่ `escalated_at IS NULL` และมี `admin_upn`:
`mark_escalated` แล้ว `send_card(card_version+1, escalate_to_admin=True)` ผู้รับ = admin คนเดียว (guard `expected_status`/`expected_card_version` ถ้า owner กดแทรก → `skipped_race`). `--dry-run` = plan only, `--no-send` = ทำ DB ไม่ยิง Power Automate.
---

## Flow 5 — merge วันที่ 1 (scan_unified)

**trigger:** วันที่ 1 03:00 · `py src/scan_unified.py --cycle YYYY-MM [--cutoff ISO+offset] [--dry-run] [--no-snapshot]`
(wrapper `scheduler/run_monthly_unified.ps1` ถ้าไม่ส่ง `-Cycle` ใช้ **เดือนก่อนหน้า** ของเครื่อง เช่น รันวันที่ 2026-12-01 ได้ `2026-11` ดู `scheduler/README.md`)

ขั้นตอน:
1. `_list_loadable` — การ์ดของ cycle ที่ `status='APPROVED'`, `responded_at < cutoff` (default = ตอนนี้), `load_status` ไม่ใช่ `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE`
   ต่อ (source_key, company) เลือกใบ `responded_at` ล่าสุด (เท่ากันใช้ `card_version` สูงกว่า) ใบที่เหลือ → `SUPERSEDED`
   (safety net: unique index ปกติกันการ์ดซ้ำที่ต้นทางแล้ว). การ์ด REJECTED/EXPIRED ไม่ถูกหยิบ
2. `merge_one` ต่อใบ — อ่านจาก **snapshot ของ `card_version` ที่ถูก APPROVE** ไม่ใช่ `hr` สด: guard → 3 ขั้น SCD2 (รายละเอียดใน `docs/design_scan_load.md`)
3. ตั้ง `approval_status.load_status` ตามผล: `LOADED` → `LOADED`, `SKIPPED_EMPTY_SOURCE` → `SKIPPED_EMPTY_SOURCE`, `REJECTED_OLDER_CYCLE` → `SKIPPED_OLDER_CYCLE` (สถานะสุดท้าย ไม่ใช่ fail), ผลอื่นทุกค่า (`FAILED_*`, `NO_CONFIG`) → `FAILED`
   (ใบ `FAILED`/`SKIPPED_EMPTY_SOURCE` ถูกหยิบใหม่ได้เมื่อรันซ้ำ; `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE` ไม่)
4. `run_closures` — rule ที่ยัง active และ `closed_from_cycle <= cycle` และยังไม่ `CLOSED` → ทุกแถว ACTIVE เป็น DELETED (ข้าม delete threshold) ผล `CLOSED`
5. monthly snapshot ต่อระบบ (`snapshot_unified.snapshot_all`) — ทำเมื่อไม่ `--dry-run`, ไม่ `--no-snapshot` และ **ไม่มี fail** จากข้อ 2-4
   (มี fail → ข้าม snapshot ทั้งหมด `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` ไม่เขียน `scan_load_log` และ exit 1). นับเป็น fail: ผล merge ใดก็ตามที่ไม่ใช่ `LOADED`/`SKIPPED_EMPTY_SOURCE`/`REJECTED_OLDER_CYCLE`
   (รวม `NO_CONFIG`, `FAILED_*`), และผล closure ที่ขึ้นต้น `FAILED`. NON_SAP ถูกทำเสมอ; SAP ทำเมื่อมี rule SAP active หรือ `dbo.sap_target` ยังมีแถว `is_active=1` (เช่นทุกบริษัท SAP ปิดแล้ว) ไม่งั้น (ไม่เคยมีข้อมูล SAP) `SNAPSHOT_NOT_APPLICABLE`.
   guard ความครบ (กลุ่ม A/B/C) และกฎ `BLOCKED` ดู `docs/design_scan_load.md` §7. บริษัทที่การ์ด `REJECTED`/`EXPIRED`/ยัง `PENDING` ไม่ถูกโหลดและไม่มีผล scan → snapshot ของระบบนั้น `BLOCKED` (exit 2) ข้อความ BLOCKED แสดงสถานะการ์ดของทุกคู่กลุ่ม A เช่น `[A] ไม่มีผล scan (สถานะการ์ดในวงเล็บ): SAP_0250/0250(REJECTED)` พร้อมแนะนำ `src/resubmit_card.py` แล้วรัน scan_unified ซ้ำ หรือ `--force`

| ผล `merge_one` / closure | ความหมาย |
|---|---|
| `LOADED` / `CLOSED` / `SKIPPED_EMPTY_SOURCE` | สำเร็จ / ปิดบริษัท / snapshot ว่าง ไม่แตะ target |
| `REJECTED_OLDER_CYCLE` | cycle < `last_cycle_id` ใน `ops.source_load_status` → `load_status = SKIPPED_OLDER_CYCLE` (สถานะสุดท้าย ไม่นับ fail, snapshot รายเดือนยังถ่าย, ไม่แตะ `ops.source_load_status`) |
| `NO_CONFIG` | source ไม่ active, ไม่มี rule active, หรือตาราง snapshot/target ไม่ตรงกัน |
| `FAILED_LOCK`, `FAILED_NO_SNAPSHOT`, `FAILED_SNAPSHOT_INCOMPLETE`, `FAILED_DQ`, `FAILED_DELETE_THRESHOLD`, `FAILED_EXCEPTION` | ล้มโดยไม่แตะ target (rollback) |

**exit code:** 0 ปกติ · 1 มี merge/closure/snapshot ล้ม · 2 snapshot รายเดือน `BLOCKED` (ข้อมูลยังไม่ครบ; ถ้ามีทั้ง fail และ BLOCKED ได้ 1). `--dry-run` ไม่เขียน target/status/snapshot ไม่รัน closure
และ exit 0 เสมอ แม้ guard ของบริษัทใดล้ม (guard ที่ล้มยังเขียนแถว `FAILED_*`/`NO_CONFIG` ลง `scan_load_log` ได้ — ดูหมายเหตุใน `docs/design_scan_load.md`).
ผล `merge_one` ของ dry-run ที่ผ่านทุก guard คือ `DRY_RUN` (ไม่เขียน log)

**ผลลัพธ์:** `dbo.non_sap_target` / `dbo.sap_target` เปลี่ยน, `approval_status.load_status`, `scan_load_log` 1 แถวต่อ merge/closure/snapshot,
`ops.source_load_status` (freshness), ตาราง `dbo.NON_SAP_<yyyyMM>` / `dbo.SAP_<yyyyMM>`

---

## Flow 6 — retention (retention_purge)

**trigger:** รายวัน 04:00 · `py src/retention_purge.py [--days N] [--batch-size N] [--max-batches N] [--dry-run]`

1. cutoff = ตอนนี้ (ICT) − `RETENTION_DAYS` (default 365; **ต่ำกว่า 30 → ปฏิเสธ**) คำนวณฝั่ง SQL, เทียบแบบ `<`
2. ลบเป็นก้อน (`DELETE TOP (batch)` default 5000, แต่ละก้อน commit): `scan_load_log` (`finished_at`), `approval_log` (`received_at`)
3. snapshot ตอนส่งการ์ด: เลือก `approval_snapshot_header` ที่ `captured_at < cutoff` **และ** คำขอจบ lifecycle
   (`approval_status.status` เป็น `REJECTED`/`EXPIRED` หรือ `APPROVED` + `load_status='LOADED'`) แล้วลบแถวใน `approval_snapshot` (7 คอลัมน์) และ
   `approval_snapshot_<non_sap|sap>` ก่อน ค่อยลบ header (FK). การ์ด `PENDING` และ `APPROVED` ที่ยังไม่ `LOADED` (รวม `SKIPPED_OLDER_CYCLE`, `SUPERSEDED`) ไม่ถูกลบ
4. **ไม่แตะ** `approval_status`, `dbo.non_sap_target`/`sap_target`, `dbo.NON_SAP_<yyyyMM>`/`SAP_<yyyyMM>`, config

`--dry-run` นับอย่างเดียว. รายละเอียด `docs/design_retention.md`. wrapper `run/retention.ps1` (มี `-DryRun`)

---

## Flow 7 — manual resend (การ์ด PENDING)

**trigger:** คนสั่ง `py run/_manual_resend.py --cycle 2026-11 --request SAP_0740:0740 [--expiry-hours 24] [--dry-run | --no-send]` (ไม่มี wrapper .ps1)
ใช้เมื่อการ์ด **ยัง PENDING** แต่ผู้รับไม่ได้รับ

1. `bump_for_manual_resend` — UPDATE แบบ atomic เฉพาะ `PENDING` + `card_version` ตรง: `card_version`+1, `resend_count`+1, ล้าง `responded_*`/`responder_role`/`load_status`/`escalated_at`, `action=RESEND`
   ไม่ใช่ PENDING → ปฏิเสธ `NOT_PENDING`; version ไม่ตรง → `STALE_CARD` (exit 2)
2. `send_card(card_version+1)` — ส่งใบใหม่ (clone/export ใหม่, `event_id` ใหม่, owner + admin)

`--dry-run` (หรือ `DRY_RUN=1`) = plan only: พิมพ์ว่าการ์ด PENDING จะถูก bump เป็น cv+1 ไม่เขียนอะไร; `--no-send` = bump + บันทึกการ์ดใหม่จริงแต่ไม่ยิง PA (ความหมายเดิมของ `--dry-run`). ไม่เขียน `approval_log`, ไม่จำกัดสิทธิ์ผู้สั่ง, ไม่มี cooldown.
ถ้า bump สำเร็จแต่ส่งล้ม แถวจะมี `card_version` ใหม่โดยผู้รับไม่ได้ใบใหม่

---

## Flow 8 — resubmit (REJECTED/EXPIRED) — `src/resubmit_card.py`
**trigger:** ผู้ดูแลสั่งเอง ไม่ auto (การ์ดที่ถูก reject แปลว่าต้องตรวจ/แก้ข้อมูลใน `hr` ก่อน) ·
`py src/resubmit_card.py --source-key K --routing-value C --cycle YYYY-MM [--dry-run | --no-send] [--expiry-hours N]`
1. อ่านแถว `approval_status` ของ (cycle, `K:C`): ไม่มี → `NOT_FOUND`; สถานะไม่ใช่ `REJECTED`/`EXPIRED` (รวม LAPSED = EXPIRED ค้าง) → `NOT_RESUBMITTABLE` (PENDING ใช้ resend, APPROVED เป็นที่สุด)
2. `--dry-run` → `PLANNED` (แสดง `new_card_version`) ไม่แก้ DB ไม่ส่ง
3. `send_card(card_version+1, expected_card_version, expected_status)`: ถ่าย snapshot ใหม่จาก `hr` ณ ตอนนี้, export Excel ใหม่, ส่งการ์ดถึง owner **และ** admin, `approval_status` กลับเป็น `PENDING` (`resend_count`+1, `action=RESEND`, ล้าง `responder_role`/`responded_by`/`responded_at`/`load_status`). แถวเปลี่ยนระหว่างทาง → `RACE_LOST` (ไม่เขียนอะไร)
4. `--no-send` = ทำงาน DB แต่ไม่เรียก Power Automate (ทดสอบ). rule ของบริษัทต้อง active (ไม่งั้น `send_card` ปฏิเสธ "ไม่พบ config")
**ผลลัพธ์:** `RESUBMITTED` / `PLANNED` / `NOT_FOUND` / `NOT_RESUBMITTABLE` / `RACE_LOST`; exit 0 = RESUBMITTED/PLANNED, 1 = อื่นๆ, 2 = error.
**หลังการ์ดใหม่ถูก approve:** รัน `scan_unified --cycle <รอบเดิม>` ซ้ำ; ถ้าตาราง snapshot รายเดือนของรอบนั้นมีแล้ว ให้ `snapshot_unified.py --overwrite` สร้างใหม่.
(logic ใน store คือ `ApprovalStatusStore.resubmit` / `can_resubmit`, `_RESUBMITTABLE = {REJECTED, EXPIRED}`)
| | **Resend** (Flow 7) | **Resubmit** (Flow 8) |
|---|---|---|
| การ์ดสถานะ | `PENDING` | `REJECTED` / `EXPIRED` |
| ผลลัพธ์ | `PENDING` v+1 | `PENDING` v+1 (cycle เดิม) |
| ใช้ผิดตัว | resend กับ REJECTED → `NOT_PENDING` | resubmit กับ PENDING → `NOT_RESUBMITTABLE` |

---

## ค่าสถานะที่ใช้ในระบบ

| คอลัมน์ | ค่า |
|---|---|
| `approval_status.status` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED` |
| `approval_status.load_status` | `NULL`, `LOADED`, `SUPERSEDED`, `SKIPPED_EMPTY_SOURCE`, `SKIPPED_OLDER_CYCLE`, `FAILED` |
| `approval_status.action` | `SENT`, `RESEND` (รวม manual resend/resubmit และ escalate เดิม), `EXPIRED`, `RESPONDED` |
| `approval_log.processing_status` | `PROCESSING`, `COMPLETED`, `FAILED`, `IGNORED` |
| `scan_load_log.result` | `LOADED`, `CLOSED`, `SKIPPED_EMPTY_SOURCE`, `NO_CONFIG`, `REJECTED_OLDER_CYCLE`, `FAILED_*`, `SNAPSHOT`, `SNAPSHOT_SKIPPED`, `SNAPSHOT_BLOCKED`, `SNAPSHOT_FAILED` (CHECK constraint ใน DB) |

---

## Legacy (CANONICAL, only used by old tests)

เส้นทางเดิมแบบ 7 คอลัมน์ + `attributes_json` ยังอยู่ในโค้ดเพื่อให้ regression test เดิมรันได้ ไม่มี source ใดใช้แล้ว:
`src/scan_load.py` (อ่าน source สด → `dbo.hr_position_target`), `src/snapshot.py`, `scheduler/run_monthly_scan.ps1`, `run/scan.ps1`, `run/snapshot.ps1`,
ตาราง `dbo.non_sap_target_old7` / `sap_target_old7` / `approval.approval_snapshot`. `HR_POSITION` เป็น source ทดสอบที่เลิกใช้ (`source_registry.active=0`, rule ปิดทั้งหมด)
→ คำสั่งในอดีตที่ใช้ `--source-key HR_POSITION` ใช้ไม่ได้อีก (`send_card` จะหยุดด้วย "ไม่พบ config")
