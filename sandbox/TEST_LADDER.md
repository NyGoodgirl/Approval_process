# Test Ladder — จาก sandbox A (ในเครื่อง) ไปถึง B (SCG จริง)

## สถานะปัจจุบัน (อัปเดต 2026-11-12)

ทดสอบ end-to-end กับ admin จริงฝั่ง SCG (`natthawu@scg.com`) แล้ว แต่ **ในรูปแบบที่ต่างจากแผนเดิม**:
ใช้ flow เดียวใน tenant MSC ส่งอีเมล Outlook ถึงทั้ง owner (MSC) และ admin (SCG) และ flow ยิงผลกลับ callback เอง
ไม่ได้มี flow แยกใน tenant SCG ตามที่ชั้น 2-3 ด้านล่างวางไว้ อีเมลข้าม tenant ได้เองโดยไม่ต้องมี flow ฝั่ง SCG

- ผลทดสอบรายเหตุการณ์ทั้งหมดอยู่ที่ `docs/test_results_events.md`
- วิธีเปิด callback + tunnel ที่ใช้จริง (ngrok static domain) อยู่ที่ `docs/callback_tunnel_setup.md`
- เนื้อหาด้านล่างคือแผนเดิมตอนที่ยังมีแค่ชั้น 0 ใช้เป็นข้อมูลอ้างอิง ชั้นที่ทำสำเร็จได้ทำคนละวิธีกับที่เขียนไว้

ที่มาเดิมของเอกสาร: ตอนเขียนมีแค่ **A** (เครื่องนี้ = Tenant MSC จำลองทั้งส่ง+รับวนในเครื่อง). เป้าหมายคือไต่ออกไปหา
**B** (Tenant SCG จริง) ทีละชั้น เพื่อให้แต่ละชั้นทดสอบ "รอยต่อ" ใหม่เพียง 1 จุด —
ถ้าชั้นไหนพัง รู้ทันทีว่าปัญหาอยู่ตรงไหน.

```
ชั้น 0  A ↔ A (localhost)                    ✅ ทำแล้ว
ชั้น 1  A endpoint ออกเน็ต (public URL)       ✅ ทำแล้ว (ngrok static domain)
ชั้น 2  B → A ขากลับจริง (SCG ยิง callback)   ⚠️ ยังไม่ได้ทำตามแผน (ไม่มี flow ฝั่ง SCG; ใช้ flow ของ MSC ยิงกลับแทน)
ชั้น 3  A → B → A ครบวงจร (การ์ดถึงคนจริง)     ✅ ผ่านในรูปแบบอีเมล Outlook ถึง admin @scg (ไม่ใช่การ์ด Teams)
```

---

## ชั้น 0 — A ↔ A ในเครื่อง ✅ (ผ่านแล้ว)

```bash
# terminal 1
python3 sandbox/mock_callback_server.py --port 8080
# terminal 2
python3 sandbox/simulate_scg_approve.py --decision APPROVE
python3 sandbox/probe_callback.py --url http://localhost:8080/approval/callback
```
พิสูจน์: ปั้นการ์ด + validate + auth + idempotency + ตอบ COMPLETED/REJECT.

---

## ชั้น 1 — expose endpoint A ออกเน็ต (ทำต่อได้เลย)

**เป้าหมาย:** พิสูจน์ว่า callback endpoint ของ A เข้าถึงได้จาก public internet
(เงื่อนไขที่ B จะยิงกลับมาได้). ยังไม่ต้องมี SCG.

**ต้องมี tunnel** (เครื่องนี้ยังไม่มี — ติดตั้งก่อน):
```bash
brew install ngrok                # ที่ใช้จริง: ตั้ง authtoken + static domain แล้ว URL ไม่เปลี่ยนเมื่อเปิดใหม่
                                  # (ดู docs/callback_tunnel_setup.md)
# cloudflared quick tunnel ก็ใช้ได้ แต่ URL สุ่มใหม่ทุกครั้งที่เปิด ต้องแก้ URL ใน PA ทุกรอบ
```

**รัน:**
```bash
# terminal 1 — เปิด callback server
python3 sandbox/mock_callback_server.py --port 8080

# terminal 2 — เปิด tunnel ชี้มาที่ 8080
cloudflared tunnel --url http://localhost:8080
#   จะได้ public URL เช่น  https://xxxx-yyyy.trycloudflare.com

# terminal 3 — ยิงทดสอบผ่าน public URL (เลียนแบบสิ่งที่ SCG จะทำ)
python3 sandbox/probe_callback.py --url https://xxxx-yyyy.trycloudflare.com/approval/callback
python3 sandbox/probe_callback.py --url https://xxxx-yyyy.trycloudflare.com/approval/callback --no-token   # ควร 401
```

**ผ่านเมื่อ:** ยิงจาก public URL แล้วได้ `200 COMPLETED` (token ถูก) และ `401` (ไม่มี token).
ถ้า `เชื่อมต่อไม่ได้` = tunnel ไม่ทำงาน / server ปิด / URL ผิด.

> ⚠️ ก่อนขึ้น production: เปลี่ยน `CALLBACK_TOKEN` ใน `.env` จาก `dev-local-token-change-me`
> เป็น token สุ่มยาว ๆ. public URL + token อ่อน = ใครก็ยิงได้.

---

## ชั้น 2 — B → A ขากลับจริง (SCG ยิง callback เข้า A)

**เป้าหมาย:** ให้ **Flow ฝั่ง SCG จริง** ยิงผลกลับมาที่ public URL ของ A (ยังไม่ต้องมีการ์ด/คนกด).

**ต้องมี (ฝั่ง SCG ทำ):** สิทธิ์สร้าง Power Automate flow ใน SCG tenant.

**ขั้นตอน:**
1. ใน A: เปิด server + tunnel (เหมือนชั้น 1) ได้ public URL
2. พิมพ์ curl ที่ Flow B ต้องใช้:
   ```bash
   python3 sandbox/probe_callback.py --url https://<tunnel>/approval/callback --print-curl
   ```
3. ฝั่ง SCG สร้าง flow ง่าย ๆ: trigger manual → action **HTTP** (POST) ตาม curl ข้างบน
   (method/URL/headers/body เหมือนกัน). กด Run.
4. ดูที่ A: terminal server จะ log การรับ + `GET /log` เห็น entry ใหม่.

**ผ่านเมื่อ:** Flow B (SCG) รันแล้ว A log ได้ `COMPLETED` → ยืนยัน cross-tenant HTTP + auth ข้าม tenant ทำงาน.

---

## ชั้น 3 — A → B → A ครบวงจร (ปลายทางสุดท้าย)

**เป้าหมาย:** การ์ดถึงคนจริงที่ SCG → กดปุ่ม → ผลเด้งกลับ A. นี่คือ flow เต็มตามภาพ Technical Flow.

**ต้องมี:**
- Flow A1 (MSC): HTTP trigger (= `POWER_AUTOMATE_FLOW_URL`) → forward ไป Flow B1 (SCG)
- Flow B1 (SCG): HTTP trigger → **Post adaptive card to a user** (`natthawu@scg.com`) → wait for response
- Flow A2 / B1: เมื่อกดปุ่ม → POST ผลกลับ public URL ของ A (เหมือนชั้น 2)
- `natthawu@scg.com` เป็น user จริงใน SCG + license Teams/Power Automate

**ทดสอบ:** ยิงการ์ดจริงด้วย `run/_test_send_scg.py` (หรือ `send_card.py` เมื่อมี ODBC) →
ไปโผล่ที่ Teams ของ `natthawu@scg.com` → กด Approve → เช็ก A log ได้ผล.

---

## สรุปสิ่งที่ "ทำได้เลย" vs "ต้องรอ"

| ชั้น | ทำได้ในเครื่องนี้? | ติดอะไร |
|---|---|---|
| 0 | ✅ เสร็จ | - |
| 1 | ✅ เสร็จ | ใช้ ngrok static domain |
| 2 | ⚠️ ไม่ได้ทำตามแผน | ใช้ flow ของ MSC ยิงกลับเอง ไม่มี flow ฝั่ง SCG |
| 3 | ✅ ผ่าน (อีเมล) | admin @scg กดอีเมลได้จริง ถ้าจะใช้การ์ด Teams ต้องมี flow ฝั่ง SCG + license |


**ข้อเสนอ (ฉบับเดิม — ล้าสมัย):** ทำชั้น 1 ให้จบก่อน แล้วส่ง public URL + curl (`--print-curl`) ให้ทีม SCG ทำชั้น 2

**ปัจจุบัน:** ชั้น 1 และ 3 ผ่านแล้ว (ดู "สถานะปัจจุบัน" ด้านบน) ถ้าจะเปลี่ยนไปใช้การ์ด Teams ข้าม tenant จริง
จึงค่อยกลับมาทำชั้น 2 (ต้องมี flow และสิทธิ์ฝั่ง SCG) ส่วนงานค้างก่อนขึ้น prod ดูหัวข้อ "8. งานที่ต้องทำต่อ" ใน `docs/test_results_events.md`
