# ผลทดสอบ event ของ flow อนุมัติ (Python ↔ Power Automate ↔ callback ↔ DB)

> **นี่คือบันทึกผลทดสอบในอดีต** ไม่ใช่คำอธิบายพฤติกรรมปัจจุบัน. ทดสอบ end-to-end บนเครื่อง dev ระหว่าง 2026-11-10 ถึง 2026-11-12
> ด้วยคำขอเดียวกัน `HR_POSITION:1000` cycle `2026-11` ส่งถึง owner และ admin พร้อมกัน.
> หลังจากนั้น `HR_POSITION` ถูกเลิกใช้ (`source_registry.active=0`, rule ปิดทั้งหมด) และระบบย้ายไปโครงสร้าง WIDE
> คำสั่ง `--source-key HR_POSITION` ในตารางข้างล่างจึงรันซ้ำไม่ได้แล้ว. พฤติกรรมปัจจุบันของแต่ละ flow ดู `docs/flow_reference.md`
> และลำดับทดสอบที่รันซ้ำได้ ดู `sandbox/TEST_LADDER.md`. ที่ไหนที่ผลในอดีตต่างจากโค้ดปัจจุบัน มีหมายเหตุ **[ปัจจุบัน]** กำกับ
> **หมายเหตุ:** ต่อมาลบ `escalate_to_admin.py` และคอลัมน์ `approval_status.escalated_at` ออกแล้ว ผลที่อ้างถึงสองอย่างนี้ในตารางข้างล่างเป็นบันทึกในอดีตเท่านั้น

เอกสารที่เกี่ยวข้อง: `docs/callback_tunnel_setup.md` (วิธีเปิด callback + ngrok, การตรวจสิทธิ์ผู้กด),
`docs/flow_reference.md` (อธิบายแต่ละ flow), `sandbox/TEST_LADDER.md` (ลำดับทดสอบ)

## 1. สภาพแวดล้อมที่ใช้ทดสอบ

| รายการ | ค่า |
|---|---|
| callback | uvicorn บน Mac พอร์ต 8080, เปิดสู่ภายนอกด้วย ngrok static domain |
| ผู้รับการ์ด | owner `owner@example.com`, admin `admin@example.com` (ค่าจริงคืออีเมลคนละ tenant: owner ใน MSC, admin ใน SCG ตั้งชั่วคราวใน `routing_rule` เพื่อทดสอบข้าม tenant) |
| ช่องทางอนุมัติ | อีเมล Outlook `Send approval email` ใน flow ของ PA (ไม่ใช่การ์ด Teams) |
| การตรวจสิทธิ์ผู้กด | เทียบด้วย UPN: ตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1` ใน `.env` ของ dev เพราะ `routing_rule` ไม่มี object id (ดูหัวข้อ 4) |
| การส่ง | `send_card.py` ส่งแยกรายผู้รับ คนละ `event_id` |
| เวลา | ทุกคอลัมน์เก็บเวลาไทย (ICT) |

## 2. ผลรายเหตุการณ์

"ตัดสินที่ชั้นไหน" คือใครเป็นคนปฏิเสธหรือรับ: **callback** (มี POST เข้ามา) หรือ **flow** (ไม่มี POST เข้า callback เลย)

| # | เหตุการณ์ | วิธีกระตุ้น | ผลที่ได้ | ตัดสินที่ | ยืนยันโดย |
|---|---|---|---|---|---|
| 1 | ส่งคำขอ | `send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11` | PA ตอบ 202 ทั้ง OWNER และ ADMIN, แถวเป็น PENDING, อีเมลถึงทั้งสองคน | - | ผม (output) + คุณ (อีเมล) |
| 2 | owner Approve ครั้งแรก | owner กด Approve | `APPROVED`, `responded_by` = owner, `responder_role` = OWNER, `approval_log` COMPLETED, owner ได้ **[Recorded]** | callback | ผม (DB + log) + คุณ (อีเมล) |
| 3 | อีกคนกดทีหลัง | admin กดหลัง owner | `approval_status` ไม่เปลี่ยน, admin ได้ **[Not Recorded]**, `approval_log` มีแถว ADMIN `COMPLETED` (ปิด audit ไม่ได้แปลว่านำไปใช้). **[ปัจจุบัน]** callback ยังตอบ `REJECTED_STAMP`/`NOT_PENDING` เหมือนเดิม (เฉพาะคนละคนหรือคนละคำตัดสิน; retry ของคำตอบเดิมที่บันทึกแล้วตอบ `COMPLETED` `already recorded` ดูหัวข้อ 4) แต่แถว `approval_log` เป็น `IGNORED` และ `error_type=NOT_PENDING` | callback (`REJECTED_STAMP`, `NOT_PENDING`) | ผม (DB + log) + คุณ (อีเมล) |
| 4 | คนเดิมกดซ้ำ | owner กดปุ่มเดิมอีกครั้ง | ปุ่มกดไม่ได้ ไม่มี POST เข้า callback | Outlook | คุณ + ผม (log ไม่มี POST) |
| 4b | ส่ง `event_id` เดิมซ้ำตรงเข้า callback | ผมยิง POST ด้วยข้อมูลเดิม | callback ตอบ `DUPLICATE_IGNORED`, ไม่เพิ่มแถวใน log | callback | ผม |
| 5 | Reject | owner กด Reject | `REJECTED`, `responder_role` = OWNER, `approval_log` decision REJECT COMPLETED | callback | ผม (DB + log); **ยังไม่ได้ยืนยันอีเมลของเคสนี้** |
| 6 | กดหลังหมดอายุ | ส่งด้วย `--expiry-hours 0` แล้ว owner กด | ไม่มี POST เข้า callback, DB ค้าง PENDING, owner ได้ **[Expired]** | flow | ผม (DB + log) + คุณ (อีเมล) |
| 7 | การ์ดใบเก่า (stale) | ส่ง `--card-version 1` แล้ว `--card-version 2` กดใบ v2 ก่อน แล้วกดใบ v1 | ใบ v2 ได้ **[Recorded]** (APPROVED, cv 2); ใบ v1 ได้ **[Not Recorded]**, ไม่มี POST เข้า callback, `approval_status` ไม่เปลี่ยน | flow | ผม (DB + log) + คุณ (อีเมล) |
| 8 | job หมดอายุ + ส่งใหม่ | `expire_and_resend.py --source-key HR_POSITION` (ตอนนั้นยังไม่มีโหมด plan-only; รันแล้วแก้ DB จริง) | v1 เป็น EXPIRED แล้วส่ง v2 ถึง OWNER และ ADMIN (202), แถวเป็น PENDING cv 2, `action = RESEND`, `waiting` = owner, `errors 0` | - | ผม (output + DB); **ยังไม่ได้ยืนยันอีเมลชุด v2** |

หมายเหตุเกี่ยวกับข้อ 7: ลำดับที่ทดสอบจริงคือกดใบใหม่ก่อน แล้วกดใบเก่า เคส "กดใบเก่าตอนที่ใบใหม่ยังรอตอบ"
**ยังไม่ได้ทดสอบกับ flow จริง** (ตั้งใจกดใบเก่าก่อน แต่กดสลับ) ส่วน `STALE_CARD` ที่ชั้น callback ไม่ได้ถูกใช้ในเส้นทางจริงของการทดสอบนี้
**[ปัจจุบัน]** มี test ครอบคลุมแล้ว: `tests/test_callback_endpoint.py` (`stale_card`, `ignored_click_logged_as_IGNORED`) และ `tests/test_store_azuresql.py` (`latest_card_guard`)

## 3. สิ่งที่ยังไม่ได้ทดสอบกับระบบจริง (Power Automate + ngrok + อีเมล/การ์ดจริง)

- admin กดก่อน owner (ทดสอบแค่ owner ก่อน) และกรณีสองคนกดพร้อมกัน (callback ป้องกันด้วย `claim` + UPDATE แบบ atomic ใน `tests/test_store_azuresql.py` `race_double_decision` แต่ไม่ได้ลองกดพร้อมกันจริง)
- อีเมลของเคส Reject (ข้อ 5), ลิงก์ View records ในอีเมล, อีเมลชุด v2 จาก job (ข้อ 8) และข้อความ "+07" ที่เห็น
- ผู้กดที่ไม่ใช่ owner หรือ admin (ควรได้ `UNAUTHORIZED_RESPONDER`) และ Bearer token ผิดหรือไม่มี (401) **ผ่าน tunnel จริง** —
  **[ปัจจุบัน]** ทั้งสองเคสมี test แบบ in-process (`tests/test_callback_endpoint.py` `unauthorized`, `auth_token`) และ mock server ใน `sandbox/` ทดสอบ 401 แล้ว แต่ยังไม่ได้ลองกับ callback ที่อยู่หลัง ngrok
- เส้นทางที่ใช้ object id (โหมด prod) ทั้งหมด เพราะ `routing_rule` ยังไม่มี object id
- `escalate_to_admin.py` กับ Power Automate จริง (ส่งการ์ดให้ admin คนเดียวเป็น card_version ใหม่) (escalate เลิกใช้แล้ว ไม่อยู่ในตารางงานจริง) และ `resubmit_card.py` กับ Power Automate จริง (มี entry point แล้ว ทดสอบกับ DB จริงแล้ว)

## 4. สิ่งที่พบระหว่างทดสอบ และสถานะปัจจุบัน

| เรื่อง | รายละเอียด | สถานะ |
|---|---|---|
| flow ล้มที่ `addHours` | flow อ่าน `expires_at_utc` แต่ Python ส่ง `expires_at` (เปลี่ยนชื่อ) ทำให้ได้ null และอีเมลไม่ถูกส่ง | แก้ใน flow แล้ว (ทำโดยเจ้าของ flow) |
| callback ปฏิเสธทุกการกด | callback ตรวจสิทธิ์แบบ fail-closed: ไม่มี object id และไม่เปิด fallback = ปฏิเสธ (ตอนต้นวันที่เคย "ผ่าน" เพราะโค้ดเดิมข้ามการตรวจเมื่อ object id ว่าง) | dev: เปิด `CALLBACK_ALLOW_UPN_FALLBACK=1`; prod: ยังต้องตัดสินใจเรื่องการยืนยันตัวตน |
| callback เปิดโล่งเมื่อ token ว่าง | โค้ดเดิม `CALLBACK_TOKEN` ว่าง = ข้ามการตรวจ Bearer | **แก้แล้ว:** fail-closed — token ว่าง = HTTP 503 `callback auth not configured`; ข้ามได้เฉพาะตั้ง `CALLBACK_ALLOW_NO_AUTH=1` โดยเจตนา (ยกเว้น `sandbox/mock_callback_server.py` ที่ยังข้าม auth เมื่อ token ว่าง) |
| `retention_purge.py` ล้ม | collation conflict ใน snapshot purge (`cycle_id` ต่าง collation) ทำให้งาน retention รายวันน่าจะล้ม | แก้แล้ว (ระบุ `COLLATE Latin1_General_100_CS_AS`); ตรวจด้วยข้อมูลจำลอง + `sandbox/_verify_wide_flow.py` ไม่มี unit test ตรงใน `tests/` |
| `approval_log` ขึ้น COMPLETED แม้ไม่ถูกนำไปใช้ | แถวของคนที่กดทีหลังดูเหมือนการตัดสินจริง ต้องดูผลที่ `approval_status` | **แก้แล้ว:** คำตอบที่ไม่เปลี่ยนสถานะ (`REJECTED_STAMP`: `NOT_PENDING`/`STALE_CARD`/`EXPIRED`) บันทึกเป็น `processing_status = IGNORED` เหตุผลที่ `error_type` ดู `sql/migrate_approval_log_ignored.sql` |
| `responder_role` ค้าง | `register_send` (resend/escalate) รีเซ็ตแถวเป็น PENDING แต่ไม่ล้าง `responder_role` (manual resend ล้าง) — ตรวจกับ DB: แถว EXPIRED ของ `HR_POSITION:1000` ยังมี `responder_role = OWNER` | **แก้แล้ว:** `register_send` (resend/resubmit) ล้าง `responder_role` ทุกครั้งเหมือน manual resend; ใครกดเก็บใน `approval_log`. (แถวทดสอบเก่าที่ระบุไว้ยังเป็นค่าที่บันทึกตอนตรวจ) |
| dry-run ไม่ใช่ read-only | `expire_and_resend --dry-run` และ `escalate_to_admin --dry-run` เคยข้ามแค่การยิง PA แต่ย้ายสถานะและส่งใหม่ลง DB จริง | **แก้แล้ว** สำหรับ 2 job นี้ (และ `-DryRun` ของ wrapper ใน `scheduler/`): `--dry-run` = ดูแผนเฉยๆ ไม่แก้ DB; ใช้ `--no-send` ถ้าต้องการแก้ DB แต่ไม่ยิง PA. **แก้ครบแล้ว:** `send_card --dry-run` และ `run/_manual_resend.py --dry-run` ก็เป็นแผนล้วนแล้ว (ดูแถวถัดไป) ไม่มีงานไหนเป็นข้อยกเว้น (ยกเว้นแถว log ของ `scan_unified` ตามที่บันทึกไว้) |
| `send_card --dry-run` บันทึก PENDING + snapshot | เคย clone snapshot + บันทึกการ์ด PENDING จริง (แค่ข้ามการยิง PA/export) ทำให้ `send_monthly` ข้ามบริษัทนั้นของรอบนั้น; `run/_manual_resend.py --dry-run` ก็ bump + บันทึกการ์ดจริง | **แก้แล้ว:** `--dry-run` (หรือ `DRY_RUN=1`) = plan only พิมพ์ JSON `PLANNED`/`WOULD_FAIL` (ผู้รับ, `rows_in_hr_now`, `columns_match`, ไฟล์ export, `existing_card`, `problems`) ไม่เขียนอะไร; พฤติกรรมเดิมคือ `--no-send` (ยังเตือนว่า `send_monthly` จะข้ามบริษัทนั้น; ล้างด้วย `scripts/_undo_dry_run_card.py`). `_manual_resend.py` เหมือนกัน: `--dry-run` = แผน, `--no-send` = bump + บันทึกการ์ดไม่ยิง PA. ฟังก์ชัน `send_card(dry_run=True)` ไม่เปลี่ยน (= `--no-send`) |
| `scan_unified` คืน exit code ไม่สะท้อน snapshot ที่ถูกบล็อก | งานรายเดือนดู "ผ่าน" แม้ snapshot รายเดือนไม่ถูกสร้างเพราะข้อมูลไม่ครบ | **แก้แล้ว:** exit 0 ปกติ, 1 มี merge/closure/snapshot ล้ม, 2 snapshot `BLOCKED` (wrapper `run_monthly_unified.ps1` แสดงคำเตือนแยก) |
| snapshot ของระบบที่ไม่มี rule active | เดิม snapshot ตกไปใช้ตารางเดิมแบบ 7 คอลัมน์ซึ่งว่าง → ได้ snapshot ว่างโดยไม่รู้ตัว | **แก้แล้ว:** ถ้าไม่มี source แบบ CANONICAL ที่ active และมีตาราง WIDE ของระบบนั้น จะถ่ายจากตาราง WIDE. เมื่อสั่งตรง `py src/snapshot_unified.py --cycle C --system X` ถ่ายได้แม้ไม่มี rule active (guard ไม่มีคู่ที่ต้องรอ = ผ่าน). ผ่าน `scan_unified`: NON_SAP ถูกทำเสมอ; SAP ที่ไม่มี rule active ถูกข้ามเป็น `SNAPSHOT_NOT_APPLICABLE` (exit 0). **แก้เพิ่มภายหลัง:** SAP ถูก snapshot ด้วยเมื่อ `dbo.sap_target` ยังมีแถว `is_active=1` แม้ไม่มี rule active (เช่นทุกบริษัท SAP ปิดแล้ว); `SNAPSHOT_NOT_APPLICABLE` เฉพาะเมื่อไม่มีทั้งสองอย่าง |
| คำตอบที่บันทึกแล้วแต่ audit ปิดไม่สำเร็จ ถูก retry แล้วขึ้น [Not Recorded] | `mark_decision` stamp การ์ดแล้ว แต่ `complete()` ล้ม (HTTP 500) PA ส่งซ้ำได้ `NOT_PENDING` → `REJECTED_STAMP` ผู้กดเห็น [Not Recorded] และ event ถูก log `IGNORED` ทั้งที่คำตัดสินถูกบันทึกแล้ว | **แก้แล้ว:** ถ้าแถวการ์ดเก็บคำตัดสินเดียวกัน (APPROVED/REJECTED), `card_version`, `responded_by` (ไม่สนตัวพิมพ์) และ `responder_role` เดียวกัน callback ปิด audit แล้วตอบ `COMPLETED` `note=already recorded`. การกดทีหลังของคนอื่น/คำตัดสินอื่น/card_version อื่นยังเป็น `REJECTED_STAMP` + `IGNORED` (เคส 3 ด้านบนไม่เปลี่ยน) |
| การ์ดถึงเฉพาะ admin แต่แถวดูเหมือนส่งถึง owner | ส่งถึง owner ไม่สำเร็จแต่ถึง admin ได้ `PENDING` โดย `event_id` เป็นของ owner (ที่ไม่ได้รับจริง) และไม่มีที่บอกว่าใครได้การ์ด | **แก้แล้ว:** `approval_status.sent_to` (`OWNER,ADMIN`/`OWNER`/`ADMIN`; NULL = ไม่ได้ส่ง เช่น `--dry-run`) และ `event_id` = ของผู้รับคนแรกที่ PA รับจริง; ถ้าถึงเฉพาะ ADMIN `send_card` พิมพ์ `[WARN]` (ดู `sql/migrate_status_sent_to_older_cycle.sql`) |
| การ์ดรอบเก่า (`REJECTED_OLDER_CYCLE`) ถูกนับเป็น `FAILED` | `scan_unified` ตั้ง `load_status = FAILED` จึงถูกหยิบซ้ำทุกรอบ ทำให้ exit 1 และ snapshot รายเดือนไม่ถูกสร้าง | **แก้แล้ว:** ตั้ง `load_status = SKIPPED_OLDER_CYCLE` (สถานะสุดท้าย ไม่นับ fail ไม่ถูกหยิบซ้ำ) และ guard ของ snapshot นับว่าครบ (ไม่อยู่กลุ่ม A). `NO_CONFIG`/`FAILED_*` ยังเป็น `FAILED` |
| `send_card --escalate-to-admin` ทำให้การ์ด owner เป็น `STALE_CARD` | flag ส่งการ์ดเฉพาะ admin ที่ `card_version` ใหม่ | **แก้แล้ว:** ลบ flag ออกจาก `send_card`; `escalate_to_admin.py` ปฏิเสธการทำงานจริง (`REFUSED`, exit 2) ถ้าไม่ใส่ `--i-know-this-is-legacy` (`--dry-run` ใช้ได้) |
| เวลาใน mock data เป็น UTC | tests และ sandbox ใช้เวลา UTC ขณะที่ระบบเก็บ ICT | แก้แล้ว (helper `scripts/_ict.py`) |

### พบจากการอ่านโค้ดตอนปรับเอกสาร (ยังไม่ได้ทดสอบกับระบบจริง)

| เรื่อง | รายละเอียดตามโค้ด |
|---|---|
| escalate ทำให้การ์ดใบเดิมของ owner เป็น stale | **แก้แล้วโดยเลิกใช้ escalate** (ไม่ลงทะเบียน task; `register_tasks.ps1` ถอน `ApprovalEscalateAdminDaily`; การ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว). ข้อสังเกตเดิม: `escalate_to_admin` ส่ง admin คนเดียวด้วย `card_version` ใหม่ ส่วนการ์ดใบเดิมของ owner (cv เดิม) ถ้ากด callback ตอบ `REJECTED_STAMP`/`STALE_CARD`. owner ได้การ์ดใหม่อีกครั้งเมื่อ job expire/resend ส่งใหม่ (ส่งให้ owner + admin) |
| resend/escalate ล้มกลางทางไม่มีการลองใหม่ | expire: แถวค้าง `EXPIRED` (ไม่อยู่ใน `list_pending` อีก) / escalate: `escalated_at` ถูกประทับแล้วจึงไม่ถูกหยิบอีก — ต้องแก้มือ (การ์ดที่ค้าง `EXPIRED`/`REJECTED` ส่งใหม่ได้ด้วย `src/resubmit_card.py`; escalate เลิกใช้แล้ว). เดิม `expire_and_resend` exit 0 เสมอ scheduler จึงไม่รู้ว่ามีใบค้าง. **แก้แล้ว:** exit 1 เมื่อมี resend ล้ม (`skipped_race` ไม่นับ), แต่ละ error มี `card_left: EXPIRED` + `fix` = คำสั่ง `resubmit_card` ที่พร้อมรัน, `run_daily_expire.ps1` พิมพ์คำเตือน. ยังไม่ retry อัตโนมัติโดยเจตนา (ใบที่ปิดด้วย `expire_pending_of_source.py` หรือ config ผิดจะล้มซ้ำทุกวัน). ตรวจกับ DB จริง: rule ปิด → exit 1, PA host ผิด → exit 1, คำสั่ง `fix` ส่งใหม่ได้ PENDING v+1, ส่งสำเร็จ → exit 0 |
| `send_card` เรียกตรงๆ ทับการ์ดเดิม | เดิมไม่มีการเช็ก: `register_send` UPDATE ทับแถวเดิมเมื่อไม่มี guard ทำให้การ์ด APPROVED/LOADED กลับเป็น PENDING, ล้าง `responded_by`/`load_status` และ `card_version` ถอยเป็นค่าที่สั่ง (`clone_on_send` ได้ `ALREADY_EXISTS` ใช้ภาพเก่า) | **แก้แล้ว:** `send_card` ปฏิเสธก่อนส่งถ้ามีการ์ดอยู่แล้วและไม่ได้ส่ง `expected_*`; `register_send` ปฏิเสธซ้อน (`CardExistsError`); `run/_manual_resend.py` ส่ง `expected_status=PENDING` |
| isolation level รั่วผ่าน connection pool | `clone_on_send` (และ snapshot รายเดือนตอนล้ม) ตั้ง SNAPSHOT แล้วปิด connection; pyodbc pool ส่ง connection เดิม (SPID เดิม ยังเป็น SNAPSHOT) ให้ `connect()` ครั้งถัดไปใน process เดียวกัน → อ่านเห็นข้อมูล ณ ตอนเริ่ม transaction เช่น `mark_decision` ได้ `STALE_CARD` กับการ์ด v1 ที่ถูกต้อง (เจอระหว่างทดสอบ ทำซ้ำได้ทุกครั้ง) | **แก้แล้ว:** `scripts/_db.py connect()` ตั้ง `READ COMMITTED` ทุก connection ที่ได้มา |
| `run_monthly_unified.ps1` ใช้เดือนปัจจุบันเป็น default | **แก้แล้ว:** ตอนนี้ default = เดือนก่อนหน้า (`(Get-Date -Day 1).AddMonths(-1)`) task วันที่ 1 จึงสั่ง cycle ของการ์ดที่ส่งวันที่ 25 เดือนก่อน; ดู `scheduler/README.md`. (คอมเมนต์ในสคริปต์บรรทัด `# cycle: default = เดือนปัจจุบัน` ยังเป็นข้อความเก่า โค้ดจริงใช้เดือนก่อนหน้า) |
| `ops.v_source_freshness` ครอบคลุมเฉพาะ source NON_SAP | **แก้แล้ว:** เดิม view กรอง `reg.source_system = 'NON_SAP'` (ตรวจกับ DB จริงแล้ว) ตอนนี้ครอบคลุม SAP ด้วยและมีคอลัมน์ `source_system` (`sql/migrate_freshness_all_systems.sql` ใช้กับ DB จริงแล้ว) |
| retention ไม่ลบ snapshot บางกลุ่ม | header ของคำขอ `APPROVED` ที่ `load_status` เป็น `FAILED`/`SKIPPED_EMPTY_SOURCE`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE` ไม่เข้าเกณฑ์ lifecycle จึงไม่ถูกลบ |

## 5. หมายเหตุสำคัญ

- เคส 4, 6, 7 ถูกตัดสินที่ flow ของ PA ไม่ใช่ callback: ความถูกต้องขึ้นกับกฎใน flow ที่ผมมองไม่เห็น
  (flow ตัดสินว่า "ตอบแล้ว/หมดอายุ/การ์ดเก่า" ได้อย่างไร) ควรให้เจ้าของ flow ยืนยันว่ากฎตรงกับของ callback
- การเทียบ UPN ยืนยันตัวตนอ่อนกว่า object id (อีเมลมาจาก flow) ใช้บน dev เท่านั้น ก่อนขึ้น prod ต้องตัดสินใจ
  เรื่องการยืนยันตัวตนผู้กด (ดู `docs/callback_tunnel_setup.md` หัวข้อ "การตรวจสิทธิ์ผู้กด")
- `resend_count` ในแถวสูง (12) เพราะรวมการส่งซ้ำระหว่างทดสอบ ไม่ใช่ resend จริง

## 6. ชุด test อัตโนมัติ

ตัวเลขเดิม (ณ วันทดสอบ ก่อนย้ายเป็น WIDE) คือ `tests/_run_all.py`: 89 passed, 0 failed (9 ชุด) และ `tests/test_expire_cutoff_unit.py`: 9 passed, 0 failed
**ตัวเลขนี้ไม่ใช่สถานะปัจจุบัน** — ปัจจุบัน `tests/_run_all.py` มี 11 ชุด (เพิ่ม `test_approval_snapshot`, `test_sap_split`, `test_source_discovery`) และเทสต์เดิมใช้ตาราง `*_old7`;
ไฟล์ผลล่าสุดใน repo (`_runall_result.txt`) เป็นของการรันก่อนเพิ่ม `test_source_discovery` (99 passed / 10 ชุด) และไม่ได้รันใหม่ตอนปรับเอกสาร
รายการทดสอบที่รันซ้ำได้และข้อควรระวัง ดู `sandbox/TEST_LADDER.md`

## 7. สถานะข้อมูลทดสอบที่ค้างอยู่ (ณ วันทดสอบ 2026-11-12)

- `HR_POSITION:1000` cycle `2026-11`: PENDING, `card_version` 2, `action` RESEND (จากข้อ 8)
- `approval_log` มี 6 แถวจากการทดสอบ
- `routing_rule` ของ `HR_POSITION/1000`: `admin_upn` ถูกตั้งเป็น admin ข้าม tenant ชั่วคราว (ค่าเดิมคือคนใน tenant เดียวกับ owner)
- `.env` ของ dev: `CALLBACK_ALLOW_UPN_FALLBACK=1` ต้องไม่ตามไป prod

**[ปัจจุบัน]** (ตรวจด้วย query แบบอ่านอย่างเดียวระหว่างปรับเอกสาร): `HR_POSITION:1000` รอบ `2026-11` เป็น `EXPIRED` `card_version` 2 (การ์ดหมดอายุหลังเลยวันที่ 1 ของเดือนถัดไป = lapse);
source `HR_POSITION` ไม่ active และทุก rule ปิด; ไม่มีการ์ด PENDING ในระบบ

**[ปัจจุบัน]** ตรวจซ้ำแบบอ่านอย่างเดียวเมื่อ 2026-11-19: ยังมีการ์ดจากการทดสอบรอบถัดมาค้างอยู่ (`NON_SAP_UPPC:6590` และ `SAP_0250:0250` รอบ `2026-12` เป็น `APPROVED`/`LOADED`; `SAP_0250:0250` รอบ `2027-01` `APPROVED` ยังไม่โหลด และรอบ `2027-02` `EXPIRED`) กับตาราง `dbo.NON_SAP_202611`, `dbo.SAP_202611`, `dbo.NON_SAP_202612`, `dbo.SAP_202612` — ห้ามลบด้วยสคริปต์ล้างข้อมูลทดสอบโดยไม่ตรวจก่อน (ดู `sandbox/TEST_LADDER.md` หัวข้อ 0)

**[ปัจจุบัน]** ข้อมูลทดสอบ WIDE ที่มีอยู่ใน DB ตอนตรวจ (read-only): การ์ด `NON_SAP_UPPC:6590` รอบ `2026-11` เป็น `APPROVED` `card_version` 3 (`responder_role = ADMIN`, `load_status = LOADED`)
และมี snapshot header ของรอบนี้ 3 เวอร์ชัน (111 แถวต่อเวอร์ชัน) — เป็นข้อมูลที่ `sandbox/_verify_excel_export.py` อ่าน (ห้ามลบ snapshot รอบ `2026-11` ของ `NON_SAP_UPPC/6590`; retention ลบได้เมื่ออายุเกิน 365 วัน).
ณ เวลาที่ตรวจ `approval.routing_rule` ทุกแถวมี `active = 0` (รวม `NON_SAP_UPPC` และ `SAP_*`) จึงยังไม่มีบริษัทใดถูกส่งการ์ดโดย `send_monthly` จนกว่า sync จะตั้ง `Active = Yes` จาก List
(sync เขียนค่า `Active` จาก List ทับ DB ทุกวัน); แถว `HR_POSITION/DEMO9` ที่ค้างมาจาก `sandbox/demo_snapshot_keep.py` ล้างด้วย `sandbox/cleanup_demo9.py`

## 8. งานที่ต้องทำต่อ

### 8.1 เก็บกวาดสภาพแวดล้อมทดสอบ

- ~~ตัดสินใจเรื่อง `admin_upn` ของ `HR_POSITION/1000`~~ — ไม่มีผลแล้ว (`HR_POSITION` เลิกใช้ rule ปิด; ผู้อนุมัติจริงมาจาก SharePoint List ผ่าน sync)
- ปิด callback และ ngrok บนเครื่อง dev เมื่อทดสอบจบ
- ลบ `CALLBACK_ALLOW_UPN_FALLBACK=1` ออกจาก `.env` (ถ้าลบแล้ว การกดจะถูกปฏิเสธทุกครั้งจนกว่าจะมี object id)
- เปลี่ยนค่าลับที่หลุดในแชทระหว่างทดสอบ: ngrok authtoken, ngrok API key, flow trigger URL (มี `sig=`) — ดู `docs/secret_rotation_checklist.md`

### 8.2 ก่อนขึ้น prod

- ตัดสินใจเรื่องยืนยันตัวตนผู้กด: Approvals ข้าม tenant ไม่ได้ ทางเลือกที่เหลือคือ Outlook + รับความเสี่ยงอย่างเป็นทางการ,
  แบ่งตามคน (Approvals สำหรับ owner, Outlook สำหรับ admin) หรือหน้าอนุมัติของเราที่ล็อกอินด้วย Entra
  (ถ้าไม่รับความเสี่ยง ต้องหา object id ของ owner และ admin จาก Entra: ตั้ง `SYNC_ENTRA_LOOKUP=1` ให้ sync เก็บลง `routing_rule` และให้ flow ส่ง `responder_object_id`)
- ย้าย callback ไปโฮสต์ถาวรบน HTTPS (ไม่ใช่ Mac + ngrok free)
- secrets: เลิกใช้บัญชี `sa`, เปลี่ยน `CALLBACK_TOKEN` จากค่า dev, ปิด `AZURE_SQL_TRUST_CERT=yes`
- flow PA: ย้ายเข้า solution ของ prod ด้วย service account และใส่ error handling รอบ `Send_to_callback`
- ยืนยันตัวเลขกับเจ้าของงาน (ปัจจุบันเป็นค่าที่ตั้งเอง): อายุการ์ด 24 ชม., job 06:00 (escalate 07:00 เลิกใช้แล้ว)
  และการส่งหา owner + admin พร้อมกันตั้งแต่แรก
- deploy โค้ด `retention_purge.py` ที่แก้แล้วไปบน VM และตรวจ log ของงานรายวัน 04:00
- ตั้ง monitoring และ backup แล้วทดสอบรอบเต็มหนึ่งเดือนใน staging

### 8.3 งานโค้ดและเอกสารที่ค้าง

- ~~เพิ่มคอลัมน์ `outcome` ใน `approval_log`~~ — ทำเป็น `processing_status = IGNORED` + `error_type` แทนแล้ว (หัวข้อ 4)
- ~~ล้าง `responder_role` เมื่อส่งการ์ดซ้ำ~~ — ทำแล้วใน `register_send`
- เพิ่ม test ให้ `retention_purge.py` และเพิ่ม `tests/test_expire_cutoff_unit.py` (กับ `tests/smoke_schema.py`) เข้า `tests/_run_all.py` (ยังไม่อยู่ใน `TESTS`; `scripts/_run_old_tests.py` รันให้ครบ 13 ชุด)
- เปลี่ยนชื่อพารามิเตอร์ `now_utc` ของ `expire_and_resend` / `escalate_to_admin` (ค่าเป็น ICT) ซึ่ง test ใช้เป็น keyword (ยังชื่อเดิม)
- `scan_unified --cutoff` ที่ไม่มี offset ถูกตีความเป็นเวลาของเครื่องที่รัน (help ระบุให้ใส่ offset แต่โค้ดไม่บังคับ) (`expire_and_resend --now` ตีความไม่มี offset เป็น ICT)
- ให้เจ้าของ flow ยืนยันกฎที่ใช้ตัดสินว่า "ตอบแล้ว/หมดอายุ/การ์ดเก่า" ใน flow ให้ตรงกับของ callback (ข้อ 5)
- รายการในหัวข้อ 4 ส่วน "พบจากการอ่านโค้ด" ที่ยังไม่มีการตัดสินใจ

### 8.4 ทดสอบเพิ่ม

ตามรายการในหัวข้อ 3 โดยเฉพาะ: admin กดก่อน owner, อีเมลของเคส Reject และชุด v2 จาก job, เคส "กดใบเก่าตอนที่ใบใหม่ยังรอตอบ",
escalate กับ Power Automate จริง (escalate เลิกใช้แล้ว ไม่ต้องทดสอบ) และ callback หลัง tunnel กับผู้กดที่ไม่มีสิทธิ์/token ผิด
