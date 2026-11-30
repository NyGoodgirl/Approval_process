# รับผลอนุมัติผ่าน SharePoint List `ApprovalLog` (แทน callback + ngrok)

Power Automate (PA) เก็บสถานะการ์ดของผู้รับแต่ละคนใน SharePoint List `ApprovalLog` แล้ว Python (`src/callback_app.py`) อ่าน List ทุก 30 นาที บันทึกผลลง DB ส่งอีเมลแจ้งผล และลบ item
ไม่ต้องมี public URL / ngrok / tunnel และรองรับผู้อนุมัติต่าง tenant เพราะตัดสินสิทธิ์ด้วยอีเมลของผู้กด

## 1. ลำดับการทำงาน

1. Python (`send_card`) ส่งการ์ดแยกรายผู้รับ (owner และ admin คนละฉบับ คนละ `event_id`)
2. PA สร้าง item ใน List ที่ `action = pending` แล้วจึงส่งอีเมลการ์ด
3. ผู้รับกด Approve หรือ Reject
   - item ยังเป็น `pending`: PA อัปเดต `action`, `responded_at`, `responder_email`
   - item ถูกลบหรือไม่ใช่ `pending` แล้ว: PA ส่ง `[Not Recorded]` ให้ผู้กดทันที
   - หมดเวลา 8 วัน หรือส่งอีเมลไม่สำเร็จ: PA ตั้ง `action = no_response` หรือ `error` แล้วหยุด flow (ถ้า item ไม่พบให้จบเงียบๆ)
4. Python อ่าน List ทุก 30 นาที เรียงตาม `responded_at` (ใครกดก่อนชนะ)
   - ตรวจสิทธิ์ (`responder_email` ตรงกับ owner/admin ใน `Approver Config`), `card_version` ใบล่าสุด, ยังไม่หมดอายุ ณ เวลาที่กด และกันซ้ำด้วย `event_id`
   - บันทึกสำเร็จ: ตั้ง `process_status = recorded` → ลบ item `pending` ของผู้รับอีกคนในคำขอเดียวกัน → ส่ง `[Recorded]` → ลบ item ของผู้กด
   - บันทึกไม่ได้ (ตัดสินไปแล้ว / ใบเก่า / หมดอายุ / ไม่มีสิทธิ์ / ข้อมูลผิด): ส่ง `[Not Recorded]` พร้อมเหตุผล → ลบ item
   - DB ล้ม: ตั้ง `process_status = failed` ไม่ลบ ลองใหม่รอบหน้า
   - ส่งอีเมลไม่สำเร็จ: item ค้างเป็น `recorded` รอบหน้าทำแค่ส่งอีเมลและลบ (ไม่บันทึกซ้ำ)
5. ส่งใหม่ (resend/resubmit): `send_card` ลบ item ของการ์ดใบเก่า (`card_version` น้อยกว่า) ก่อนส่งใบใหม่
6. `expire_and_resend` (06:00) อ่านผลใน List ก่อนทุกครั้ง เพื่อไม่ให้คำตอบที่กดก่อนหมดอายุแต่ยังไม่ถูกอ่าน หายเมื่อการ์ดถูก mark EXPIRED
7. ปิดรอบวันที่ 1 เวลา 06:00 (`run_close_cycle.ps1`): อ่านผลรอบสุดท้าย แล้วลบ item ที่ค้างของเดือนก่อนทั้งหมด (แจ้งผู้ดูแลถ้ามีผลกดที่บันทึกไม่ได้)

## 2. อีเมลที่ระบบส่ง

| อีเมล | กรณี | ผู้ส่ง | เมื่อไร |
|---|---|---|---|
| `[Recorded]` | บันทึกผล Approve/Reject ลง DB สำเร็จ | Python | รอบถัดไป (ไม่เกิน ~30 นาที) |
| `[Not Recorded]` | owner และ admin กดทั้งคู่ก่อน Python ประมวลผล คนที่กดทีหลัง | Python | ไม่เกิน ~30 นาที |
| `[Not Recorded]` | อีเมลหมดอายุก่อนกด | Python | ไม่เกิน ~30 นาที |
| `[Not Recorded]` | ผู้กดไม่มีสิทธิ์ | Python | ไม่เกิน ~30 นาที |
| `[Not Recorded]` | มีคนตอบไปแล้วและ Python ลบ item ของผู้รับอีกคนแล้ว / กดอีเมลฉบับเก่าหลัง resend / กดหลังปิดรอบ | PA | ทันทีที่กด |
| ไม่มีอีเมล | ครบ 8 วันไม่มีใครกด | - | - |
| แจ้งผู้ดูแล | PA ตั้ง `error` หรือ Python บันทึกผลไม่สำเร็จติดกันหลายรอบ | Python | รอบที่พบ (ที่ `ADMIN_ALERT_EMAIL`) |

อีเมลจากสองฝั่งใช้รูปแบบเดียวกันและส่งจากบัญชีเดียวกัน Python ส่งด้วย Graph `sendMail` จาก `MAIL_SENDER` (ต้องให้ Entra app มีสิทธิ์ `Mail.Send` แบบ application พร้อม admin consent และควรจำกัดด้วย application access policy ให้ส่งได้จากกล่องนี้เท่านั้น) ถ้า `MAIL_SENDER` ว่าง ระบบบันทึกผลและลบ item ตามปกติแต่ไม่ส่งอีเมล

## 3. สร้าง/ตรวจ List

```bash
py scripts/setup_sharepoint_lists.py --dry-run   # ดูแผน
py scripts/setup_sharepoint_lists.py             # สร้าง/เติมคอลัมน์ ApprovalLog (รันซ้ำได้)
```

ชื่อ List ตั้งได้ที่ `SP_RESULT_LIST` (default `ApprovalLog`) ใช้ `SP_SITE_URL`/`SP_TENANT`/`SP_CLIENT_ID`/`SP_CLIENT_SECRET` ชุดเดียวกับ `Approver Config` Entra app ต้องอ่าน เขียน และลบ item ใน List นี้ได้

| คอลัมน์ | ใครเขียน | ความหมาย |
|---|---|---|
| `event_id` | PA | `event_id` จาก payload การ์ดของผู้รับคนนั้น |
| `request_id`, `cycle_id`, `card_version` | PA | จาก payload การ์ด (Python ใช้หาการ์ดและ item ของผู้รับอีกคน) |
| `action` | PA | `pending` → `approve` / `reject` หรือ `no_response` / `error` |
| `responded_at` | PA | เวลาที่กด (เวลาปัจจุบัน ณ ตอนอัปเดต) ใช้เรียงลำดับและเช็กหมดอายุ |
| `responder_email` | PA | อีเมลของคนที่กด (ใช้ตัดสินสิทธิ์และเป็นผู้รับอีเมลผลลัพธ์) |
| `process_status` | Python | `new` (PA ปล่อยว่าง) → `recorded` / `failed` |

## 4. แก้ flow ของ Power Automate (ทำเองในหน้า make.powerautomate.com)

1. ลบ step `Send_to_callback` (HTTP POST เข้า ngrok) และ header `Authorization`
2. ก่อนส่งอีเมลการ์ด: **SharePoint: Create item** ใส่ `event_id`, `request_id`, `cycle_id`, `card_version` (จาก payload), `action = pending` (ห้ามใส่ `process_status`)
3. หลังผู้รับกด: ค้น item จาก `event_id`
   - พบและ `action = pending`: **Update item** ใส่ `action` (`approve`/`reject`), `responded_at` = เวลาปัจจุบัน, `responder_email`
   - ไม่พบ หรือ `action` ไม่ใช่ `pending`: ส่ง `[Not Recorded]` ถึงผู้กดทันที พร้อมเหตุผลสั้นๆ
4. หมดเวลา 8 วัน หรือส่งอีเมลไม่สำเร็จ: ตั้ง `action = no_response` / `error` (ถ้าหา item ไม่พบ ให้จบเงียบๆ ไม่ถือเป็น error เพราะ Python อาจลบไปแล้ว)
5. ข้อความตอบกลับผู้กดหน้าการ์ด: ผลจะถูกบันทึกภายในประมาณ 30 นาที และจะได้อีเมล `[Recorded]` หรือ `[Not Recorded]`

## 5. สิทธิ์ (สำคัญ)

ระบบเชื่อ `responder_email` ที่ PA เขียนลง item ดังนั้นสิทธิ์เขียน List คือด่านความปลอดภัย:
- ให้เฉพาะ connection ที่ใช้ใน flow ของ PA สร้างและอัปเดต item ได้ คนทั่วไปอ่านอย่างเดียวหรือไม่มีสิทธิ์
- เปิด version history ของ List เพื่อดูว่าใครเพิ่ม/แก้ item
- Entra app ของ Python ต้องมีสิทธิ์อ่าน/เขียน/ลบ item และ `Mail.Send`

## 6. ผู้อนุมัติต่าง tenant

- สิทธิ์ตัดสินด้วยอีเมล: `responder_email` ต้องตรงกับ `Data Owner Email` / `Admin Email` ใน `Approver Config` (ไม่สนตัวพิมพ์) ไม่ใช้ Entra object id
- ใส่อีเมลที่ PA ส่งมาจริง ให้ทดสอบกดจริงหนึ่งครั้งแล้วดู `responder_email` ใน item และเหตุผลใน log ถ้าไม่ผ่าน (`NOT_OWNER_OR_ADMIN`)

## 7. รัน

```bash
py src/callback_app.py --dry-run                 # ดู item ที่รอ ไม่เขียน DB/List ไม่ส่งอีเมล
py src/callback_app.py                           # หนึ่งรอบ
py src/callback_app.py --close-cycle 2026-11     # ปิดรอบ (หรือ auto = เดือนก่อนหน้า)
```

ตั้งเวลาด้วย `scheduler/register_tasks.ps1`: `ApprovalPollResults` ทุก 30 นาที (`-PollMinutes`) และ `ApprovalCloseCycleMonthly` วันที่ 1 เวลา 06:00 (`-CloseCycleTime`)
exit code: 0 ปกติ · 1 มี item ที่บันทึกลง DB ไม่ได้รอบนี้ (ลองใหม่เอง) · 2 อ่าน List ไม่ได้
ทุกรอบมี lock ไฟล์ จึงไม่ทับกันเมื่อ task 30 นาที, expire และปิดรอบรันพร้อมกัน

## 8. การแจ้งผู้ดูแล

`ADMIN_ALERT_EMAIL` ได้รับอีเมล `[Approval Alert]` เมื่อ PA ตั้ง `error`, item บันทึกลง DB ไม่ได้ครบ `ALERT_AFTER_MINUTES` (default 90 นาที, แจ้งครั้งเดียวต่อ item ภายในช่วง 1 รอบ), อีเมลผลลัพธ์ส่งไม่สำเร็จ, ข้อมูลใน item ผิดรูปแบบ หรือปิดรอบแล้วยังมีผลกดที่บันทึกไม่ได้ ถ้าไม่ตั้งค่า ระบบพิมพ์ `[ALERT]` ลง log ของ task แทน

## 9. ลำดับเปลี่ยนผ่านที่แนะนำ

1. ตั้ง `MAIL_SENDER`/`ADMIN_ALERT_EMAIL` และขอสิทธิ์ `Mail.Send` (หรือเว้นว่างถ้ายังไม่ส่งอีเมลจาก Python)
2. แก้ flow PA ตามข้อ 4 แล้วกดการ์ดทดสอบ 1 ใบ (บริษัททดสอบ) ตรวจ `approval_status`, อีเมล `[Recorded]` และ item ถูกลบ
3. ลองกดทั้ง owner และ admin ก่อนรอบอ่านถัดไป เพื่อดู `[Not Recorded]` ของคนที่สอง
4. ลงทะเบียน task ด้วย `register_tasks.ps1`
5. หยุด uvicorn/ngrok และลบ `CALLBACK_TOKEN`, `CALLBACK_ALLOW_UPN_FALLBACK`, `CALLBACK_ALLOW_NO_AUTH` ออกจาก `.env` (ทาง HTTP เดิมอยู่ที่ `legacy_callback/`)
