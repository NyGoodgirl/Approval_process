# ผลทดสอบ event ของ flow อนุมัติ (Python ↔ Power Automate ↔ callback ↔ DB)

ทดสอบ end-to-end บนเครื่อง dev ระหว่าง 2026-11-10 ถึง 2026-11-12 ด้วยคำขอเดียวกัน
`HR_POSITION:1000` cycle `2026-11` ส่งถึง owner และ admin พร้อมกัน

เอกสารที่เกี่ยวข้อง: `docs/callback_tunnel_setup.md` (วิธีเปิด callback + ngrok, การตรวจสิทธิ์ผู้กด),
`docs/flow_reference.md` (อธิบายแต่ละ flow), `sandbox/TEST_LADDER.md` (ลำดับทดสอบข้าม tenant ฉบับเก่า)

## 1. สภาพแวดล้อมที่ใช้ทดสอบ

| รายการ | ค่า |
|---|---|
| callback | uvicorn บน Mac พอร์ต 8080, เปิดสู่ภายนอกด้วย ngrok static domain |
| ผู้รับการ์ด | owner `natthuns@metrosystems.co.th`, admin `natthawu@scg.com` (admin คือค่าที่ตั้งชั่วคราวใน `routing_rule` เพื่อทดสอบข้าม tenant) |
| ช่องทางอนุมัติ | อีเมล Outlook `Send approval email` ใน flow ของ PA |
| การตรวจสิทธิ์ผู้กด | เทียบด้วย UPN: ตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1` ใน `.env` ของ dev เพราะ `routing_rule` ไม่มี object id (ดูหัวข้อ 4) |
| การส่ง | `send_card.py` ส่งแยกรายผู้รับ คนละ `event_id` (โค้ดปัจจุบัน) |
| เวลา | ทุกคอลัมน์เก็บเวลาไทย (ICT) |

## 2. ผลรายเหตุการณ์

"ตัดสินที่ชั้นไหน" คือใครเป็นคนปฏิเสธหรือรับ: **callback** (มี POST เข้ามา) หรือ **flow** (ไม่มี POST เข้า callback เลย)

| # | เหตุการณ์ | วิธีกระตุ้น | ผลที่ได้ | ตัดสินที่ | ยืนยันโดย |
|---|---|---|---|---|---|
| 1 | ส่งคำขอ | `send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11` | PA ตอบ 202 ทั้ง OWNER และ ADMIN, แถวเป็น PENDING, อีเมลถึงทั้งสองคน | - | ผม (output) + คุณ (อีเมล) |
| 2 | owner Approve ครั้งแรก | owner กด Approve | `APPROVED`, `responded_by` = owner, `responder_role` = OWNER, `approval_log` COMPLETED, owner ได้ **[Recorded]** | callback | ผม (DB + log) + คุณ (อีเมล) |
| 3 | อีกคนกดทีหลัง | admin กดหลัง owner | `approval_status` ไม่เปลี่ยน, admin ได้ **[Not Recorded]**, `approval_log` มีแถว ADMIN `COMPLETED` (ปิด audit ไม่ได้แปลว่านำไปใช้) | callback (`REJECTED_STAMP`, `NOT_PENDING`) | ผม (DB + log) + คุณ (อีเมล) |
| 4 | คนเดิมกดซ้ำ | owner กดปุ่มเดิมอีกครั้ง | ปุ่มกดไม่ได้ ไม่มี POST เข้า callback | Outlook | คุณ + ผม (log ไม่มี POST) |
| 4b | ส่ง `event_id` เดิมซ้ำตรงเข้า callback | ผมยิง POST ด้วยข้อมูลเดิม | callback ตอบ `DUPLICATE_IGNORED`, ไม่เพิ่มแถวใน log | callback | ผม |
| 5 | Reject | owner กด Reject | `REJECTED`, `responder_role` = OWNER, `approval_log` decision REJECT COMPLETED | callback | ผม (DB + log); **ยังไม่ได้ยืนยันอีเมลของเคสนี้** |
| 6 | กดหลังหมดอายุ | ส่งด้วย `--expiry-hours 0` แล้ว owner กด | ไม่มี POST เข้า callback, DB ค้าง PENDING, owner ได้ **[Expired]** | flow | ผม (DB + log) + คุณ (อีเมล) |
| 7 | การ์ดใบเก่า (stale) | ส่ง `--card-version 1` แล้ว `--card-version 2` กดใบ v2 ก่อน แล้วกดใบ v1 | ใบ v2 ได้ **[Recorded]** (APPROVED, cv 2); ใบ v1 ได้ **[Not Recorded]**, ไม่มี POST เข้า callback, `approval_status` ไม่เปลี่ยน | flow | ผม (DB + log) + คุณ (อีเมล) |
| 8 | job หมดอายุ + ส่งใหม่ | `expire_and_resend.py --source-key HR_POSITION` | v1 เป็น EXPIRED แล้วส่ง v2 ถึง OWNER และ ADMIN (202), แถวเป็น PENDING cv 2, `action = RESEND`, `waiting` = owner, `errors 0` | - | ผม (output + DB); **ยังไม่ได้ยืนยันอีเมลชุด v2** |

หมายเหตุเกี่ยวกับข้อ 7: ลำดับที่ทดสอบจริงคือกดใบใหม่ก่อน แล้วกดใบเก่า เคส "กดใบเก่าตอนที่ใบใหม่ยังรอตอบ"
**ยังไม่ได้ทดสอบ** (ตั้งใจกดใบเก่าก่อน แต่กดสลับ) ส่วน `STALE_CARD` ที่ชั้น callback ไม่ได้ถูกใช้ในเส้นทางจริง
มี test ครอบคลุมอยู่ใน `tests/test_store_azuresql.py` (`latest_card_guard`)

## 3. สิ่งที่ยังไม่ได้ทดสอบ

- admin กดก่อน owner (ทดสอบแค่ owner ก่อน) และกรณีสองคนกดพร้อมกัน
- อีเมลของเคส Reject (ข้อ 5), ลิงก์ View records ในอีเมล, อีเมลชุด v2 จาก job (ข้อ 8) และข้อความ "+07" ที่เห็น
- ผู้กดที่ไม่ใช่ owner หรือ admin (ควรได้ `UNAUTHORIZED_RESPONDER`) และ Bearer token ผิดหรือไม่มี (401) บน callback จริง
  (401 ทดสอบแค่กับ mock server ใน `sandbox/`)
- เส้นทางที่ใช้ object id (โหมด prod) ทั้งหมด เพราะ `routing_rule` ยังไม่มี object id
- `escalate_to_admin.py` ในดีไซน์ใหม่ที่ส่งหา owner และ admin พร้อมกันตั้งแต่แรก, resubmit (ไม่มี entry point)

## 4. สิ่งที่พบระหว่างทดสอบ

| เรื่อง | รายละเอียด | สถานะ |
|---|---|---|
| flow ล้มที่ `addHours` | flow อ่าน `expires_at_utc` แต่ Python ส่ง `expires_at` (เปลี่ยนชื่อ) ทำให้ได้ null และอีเมลไม่ถูกส่ง | แก้ใน flow แล้ว (คุณทำ) |
| callback ปฏิเสธทุกการกด | callback ตรวจสิทธิ์แบบ fail-closed: ไม่มี object id และไม่เปิด fallback = ปฏิเสธ (ตอนต้นวันที่เคย "ผ่าน" เพราะโค้ดเดิมข้ามการตรวจเมื่อ object id ว่าง) | dev: เปิด fallback; prod: ยังต้องตัดสินใจเรื่องการยืนยันตัวตน |
| `retention_purge.py` ล้ม | collation conflict ใน snapshot purge (`cycle_id` ต่าง collation) ทำให้งาน retention รายวันน่าจะล้ม | แก้แล้ว ทดสอบด้วยข้อมูลจำลองผ่าน |
| `approval_log` ขึ้น COMPLETED แม้ไม่ถูกนำไปใช้ | แถวของคนที่กดทีหลังดูเหมือนการตัดสินจริง ต้องดูผลที่ `approval_status` | ยังไม่แก้ (เสนอเพิ่มคอลัมน์ `outcome`) |
| `responder_role` ค้าง | การส่งซ้ำรีเซ็ตแถวเป็น PENDING แต่ไม่ล้าง `responder_role` | ยังไม่แก้ |
| dry-run ไม่ใช่ read-only | `expire_and_resend --dry-run` และ `escalate_to_admin --dry-run` ข้ามแค่การยิง PA แต่ย้ายสถานะและส่งใหม่ลง DB จริง | แก้แล้วสำหรับ `expire_and_resend` และ `escalate_to_admin`: `--dry-run` = ดูแผนเฉยๆ ไม่แก้ DB (ใช้ `--no-send` ถ้าต้องการแก้ DB แต่ไม่ยิง PA). `send_card --dry-run` ยังบันทึก PENDING + snapshot (มีคำเตือนตอนรัน) |
| เวลาใน mock data เป็น UTC | tests และ sandbox ใช้เวลา UTC ขณะที่ระบบเก็บ ICT | แก้แล้ว (helper `scripts/_ict.py`) |

## 5. หมายเหตุสำคัญ

- เคส 4, 6, 7 ถูกตัดสินที่ flow ของ PA ไม่ใช่ callback: ความถูกต้องขึ้นกับกฎใน flow ที่ผมมองไม่เห็น
  (flow ตัดสินว่า "ตอบแล้ว/หมดอายุ/การ์ดเก่า" ได้อย่างไร) ควรให้เจ้าของ flow ยืนยันว่ากฎตรงกับของ callback
- การเทียบ UPN ยืนยันตัวตนอ่อนกว่า object id (อีเมลมาจาก flow) ใช้บน dev เท่านั้น ก่อนขึ้น prod ต้องตัดสินใจ
  เรื่องการยืนยันตัวตนผู้กด (ดู `docs/callback_tunnel_setup.md` หัวข้อ "การตรวจสิทธิ์ผู้กด")
- `resend_count` ในแถวสูง (12) เพราะรวมการส่งซ้ำระหว่างทดสอบ ไม่ใช่ resend จริง

## 6. ชุด test อัตโนมัติ (รันหลังแก้เวลาเป็น ICT)

- `tests/_run_all.py`: 89 passed, 0 failed (9 ชุด)
- `tests/test_expire_cutoff_unit.py`: 9 passed, 0 failed (รวมเคสขอบเขตเวลาไทย 2 เคสที่เพิ่ม)

## 7. สถานะข้อมูลทดสอบที่ค้างอยู่

- `HR_POSITION:1000` cycle `2026-11`: PENDING, `card_version` 2, `action` RESEND (จากข้อ 8)
- `approval_log` มี 6 แถวจากการทดสอบ
- `routing_rule` ของ `HR_POSITION/1000`: `admin_upn` = `natthawu@scg.com` (ค่าเดิม `natthuns@METROSYSTEMS.CO.TH`)
- `.env` ของ dev: `CALLBACK_ALLOW_UPN_FALLBACK=1` ต้องไม่ตามไป prod

## 8. งานที่ต้องทำต่อ

### 8.1 เก็บกวาดสภาพแวดล้อมทดสอบ

- ตัดสินใจเรื่อง `admin_upn` ของ `HR_POSITION/1000` ใน DB: คืนเป็น `natthuns@METROSYSTEMS.CO.TH` หรือคง `natthawu@scg.com` ไว้ทดสอบข้าม tenant
- ปิด callback และ ngrok บนเครื่อง dev เมื่อทดสอบจบ
- ลบ `CALLBACK_ALLOW_UPN_FALLBACK=1` ออกจาก `.env` (ถ้าลบแล้ว การกดจะถูกปฏิเสธทุกครั้งจนกว่าจะมี object id)
- เปลี่ยนค่าลับที่หลุดในแชทระหว่างทดสอบ: ngrok authtoken, ngrok API key, flow trigger URL (มี `sig=`)

### 8.2 ก่อนขึ้น prod

- ตัดสินใจเรื่องยืนยันตัวตนผู้กด: Approvals ข้าม tenant ไม่ได้ ทางเลือกที่เหลือคือ Outlook + รับความเสี่ยงอย่างเป็นทางการ,
  แบ่งตามคน (Approvals สำหรับ owner, Outlook สำหรับ admin) หรือหน้าอนุมัติของเราที่ล็อกอินด้วย Entra
  (ถ้าไม่รับความเสี่ยง ต้องหา object id ของ owner และ admin จาก Entra แล้วใส่ใน `routing_rule`)
- ย้าย callback ไปโฮสต์ถาวรบน HTTPS (ไม่ใช่ Mac + ngrok free)
- secrets: เลิกใช้บัญชี `sa`, เปลี่ยน `CALLBACK_TOKEN` จากค่า dev, ปิด `AZURE_SQL_TRUST_CERT=yes`
- flow PA: ย้ายเข้า solution ของ prod ด้วย service account และใส่ error handling รอบ `Send_to_callback`
- ยืนยันตัวเลขกับเจ้าของงาน (ปัจจุบันเป็นค่าที่ตั้งเอง): อายุการ์ด 24 ชม., job 06:00/07:00, `ESCALATE_LEAD_DAYS=1`
  และการส่งหา owner + admin พร้อมกันตั้งแต่แรก
- deploy โค้ด `retention_purge.py` ที่แก้แล้วไปบน VM และตรวจ log ของงานรายวัน 04:00
- ตั้ง monitoring และ backup แล้วทดสอบรอบเต็มหนึ่งเดือนใน staging

### 8.3 งานโค้ดและเอกสารที่ค้าง

- เพิ่มคอลัมน์ `outcome` ใน `approval_log` ให้แยก "ถูกนำไปใช้" ออกจาก "ถูกปฏิเสธ"
- ล้าง `responder_role` เมื่อส่งการ์ดซ้ำ
- เพิ่ม test ให้ `retention_purge.py` และเพิ่ม `tests/test_expire_cutoff_unit.py` เข้า `tests/_run_all.py`
- เปลี่ยนชื่อพารามิเตอร์ `now_utc` ของ `expire_and_resend` / `escalate_to_admin` (ค่าเป็น ICT) ซึ่ง test ใช้เป็น keyword
- `--cutoff` ที่ไม่มี offset ถูกตีความเป็นเวลาของเครื่องที่รัน ควรบังคับให้ระบุ offset
- `src/approval_store.py` อ้างถึง `docs/time_zone.md` ที่ไม่มีไฟล์จริง
- ให้เจ้าของ flow ยืนยันกฎที่ใช้ตัดสินว่า "ตอบแล้ว/หมดอายุ/การ์ดเก่า" ใน flow ให้ตรงกับของ callback (ข้อ 5)

### 8.4 ทดสอบเพิ่ม

ตามรายการในหัวข้อ 3 โดยเฉพาะ: ผู้กดที่ไม่ใช่ owner/admin, token ผิดบน callback จริง, admin กดก่อน owner,
อีเมลของเคส Reject และชุด v2 จาก job และเคส "กดใบเก่าตอนที่ใบใหม่ยังรอตอบ"
