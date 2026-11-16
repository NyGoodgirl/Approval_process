# Callback + ngrok tunnel — วิธีเปิดและทดสอบ

เอกสารนี้รวมทุกอย่างที่ต้องทำเพื่อให้ Power Automate (PA) ยิงผล approve/reject
กลับมาเขียนลง DB ได้ — ผ่าน callback endpoint บนเครื่อง mac + ngrok static tunnel.

> context: PA เป็น cloud, callback_app รันบน localhost — ต้องมี public tunnel
> เป็น "ทางเข้า" จาก internet → เครื่องนี้. ใช้ ngrok **static domain** URL จึงคงที่
> ตั้งใน PA ครั้งเดียว ทดสอบซ้ำได้ไม่ต้องแก้ URL อีก.

---

## ค่าคงที่ของ setup นี้

| สิ่ง | ค่า |
|---|---|
| callback port (localhost) | `8080` |
| ngrok static domain | `tightness-custodian-suffix.ngrok-free.dev` |
| callback endpoint (ที่ PA ต้องยิง) | `https://tightness-custodian-suffix.ngrok-free.dev/approval/callback` |
| health check | `https://tightness-custodian-suffix.ngrok-free.dev/health` |
| callback auth | `Authorization: Bearer <CALLBACK_TOKEN จาก .env>` |

> ngrok authtoken ตั้งไว้ในเครื่องแล้ว (`~/Library/Application Support/ngrok/ngrok.yml`)
> — เป็นความลับ, ผูกกับ ngrok account, ไม่เก็บใน repo.

---

## ✅ สิ่งที่ต้องทำ (ครั้งเดียว) — ฝั่ง Power Automate

1. เปิด flow ใน make.powerautomate.com → ไปที่ step **`Send_to_callback`**
2. ตั้ง URL ปลายทางเป็น:
   ```
   https://tightness-custodian-suffix.ngrok-free.dev/approval/callback
   ```
   ⚠️ ต้องมี path `/approval/callback` ต่อท้าย (ไม่ใช่ domain เปล่า)
3. ใส่ header:
   ```
   Authorization: Bearer <CALLBACK_TOKEN>
   ```
   (ใส่ค่าให้ตรงกับ `CALLBACK_TOKEN` ใน `.env` — อย่า hardcode token จริงในเอกสาร;
    ถ้า token ไม่ตรง callback ตอบ 401)
4. Save flow

ทำครั้งเดียวพอ — static domain ไม่เปลี่ยน แม้ปิด/เปิด tunnel ใหม่.

---

## 🔁 สิ่งที่ต้องทำทุกครั้งก่อนทดสอบ — ฝั่งเครื่อง mac

เปิด 2 process นี้ค้างไว้ (ปิด terminal/เครื่อง sleep = process ตาย ต้องเปิดใหม่
แต่ URL เท่าเดิม ไม่ต้องแตะ PA):

### 1) callback app (uvicorn) — รับผลจาก PA แล้วเขียน DB
```bash
DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
  .venv/bin/python -m uvicorn callback_app:app \
  --app-dir src --host 0.0.0.0 --port 8080
```
> ต้องมี `DYLD_LIBRARY_PATH` ชี้ openssl@3 ไม่งั้น ODBC Driver 18 โหลด OpenSSL ไม่ได้
> (เครื่องนี้ default เป็น OpenSSL 4 ที่ driver ไม่รองรับ).

### 2) ngrok tunnel — เปิด public URL ชี้มาที่ port 8080
```bash
ngrok http --url=tightness-custodian-suffix.ngrok-free.dev 8080
```

### 3) verify ว่าทะลุถึง callback
```bash
curl -s https://tightness-custodian-suffix.ngrok-free.dev/health
# ควรได้: {"status":"ok"}
```

---

## 🧪 ขั้นตอนทดสอบ end-to-end

1. เปิด callback + ngrok (ด้านบน) + ยืนยัน health ตอบ ok
2. ยิงการ์ด (approver ดึงจาก DB — ไม่ hardcode):
   ```bash
   DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
     .venv/bin/python src/send_card.py \
     --source-key HR_POSITION --routing-value 1000 --cycle 2026-11
   ```
   คาดหวัง: `ส่งการ์ดไป Power Automate แล้ว (HTTP 202)` + status `SUBMITTED`
3. เปิด Teams ที่ `natthuns@metrosystems.co.th` → กด **Approve** หรือ **Reject** บนการ์ด
4. PA จะ POST ผลกลับมาที่ tunnel → callback เขียนผลลง `approval.approval_status`
5. ดู log ของ callback app ว่ามี `POST /approval/callback` เข้ามาและตอบ 200

---

## ตรวจผลใน DB (ว่า callback เขียนสำเร็จ)

```bash
DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
  .venv/bin/python run/_show_request.py   # (ถ้ามี) หรือ query approval_status ตรง ๆ
```
ดู `status` เปลี่ยนจาก `PENDING` → `APPROVED`/`REJECTED`, และ `responded_by`, `responded_at` ถูกเติม.

---

## config DB ที่มีอยู่ (routing_rule active)

| source_key | routing_value | approver | target |
|---|---|---|---|
| HR_POSITION | 1000 | natthuns@metrosystems.co.th | dbo.hr_position_scd2 |
| HR_POSITION | DEMO9 | demo@example.com | dbo.non_sap_target |

ใช้ **HR_POSITION / 1000** สำหรับทดสอบ (approver เป็นเมลจริง การ์ดเข้า Teams ได้).

---

## troubleshooting

| อาการ | สาเหตุ / วิธีแก้ |
|---|---|
| PA run fail: host `...trycloudflare.com` resolve ไม่ได้ | tunnel เดิมตาย — ตอนนี้ย้ายมา ngrok static domain แล้ว ใช้ URL ด้านบน |
| callback ตอบ 401 | `Authorization: Bearer` ใน PA ไม่ตรง `CALLBACK_TOKEN` ใน `.env` |
| `ERR_NGROK_105` ตอนเปิด ngrok | authtoken ผิด (ใช้ API key `rd_...` แทน authtoken) — เอา authtoken จริงจาก dashboard |
| ODBC: `OpenSSL library could not be loaded` | ลืมใส่ `DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` |
| DB login timeout | เครื่องเข้าไม่ถึง DB (`10.200.178.37`) — ต่อ VPN/วง network องค์กรก่อน |
| PA ตอบ 202 แต่ callback ไม่เข้า | 202 = PA รับ request; ดู PA run history ว่า step `Send_to_callback` fail ไหม |
| callback ตอบ `UNAUTHORIZED_RESPONDER` (`NOT_OWNER_OR_ADMIN`) ทุกครั้งที่กด | `routing_rule` ไม่มี object id และ flow ส่ง `responder_object_id` ว่าง (Outlook ไม่บอกว่าใครกด) — ดู "การตรวจสิทธิ์ผู้กด" ด้านล่าง |
| callback ตอบ HTTP 503 `callback auth not configured` | `CALLBACK_TOKEN` ว่าง — callback ปฏิเสธทุกคำขอ (fail-closed) ตั้ง token หรือ (dev เท่านั้น) `CALLBACK_ALLOW_NO_AUTH=1` |
| อีเมลถึงคนที่สองแล้ว callback ตอบ HTTP 400 `event conflict` | สองคนใช้ `event_id` เดียวกัน — ปัจจุบัน `send_card.py` ส่งแยกรายผู้รับคนละ `event_id` อยู่แล้ว ถ้ายังเจอแปลว่า flow ใช้ `event_id` ผิดตัว |
| กดซ้ำในอีเมลเดิมไม่มีอะไรเกิดขึ้น | ปุ่มอนุมัติของ Outlook ใช้ตอบได้ครั้งเดียว คำขอไม่ถึง callback เลย (ปลอดภัย แต่ไม่มีอีเมล [Not Recorded]) |

---

## การตรวจสิทธิ์ผู้กด (callback authz)

callback ตรวจว่าผู้กดคือ owner หรือ admin ของ `routing_rule` (อ่านจากแถว `approval_status` ไม่ใช่จาก payload):

- ถ้า config **มี object id**: ต้องส่ง `responder_object_id` ที่ตรงกันเท่านั้น (UPN ตรงอย่างเดียวไม่ผ่าน) — นี่คือโหมด prod
- ถ้า config **ไม่มี object id**: เทียบ UPN ได้เฉพาะเมื่อตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1`
  ซึ่งยืนยันตัวตนอ่อนกว่า (อีเมลมาจาก flow ไม่ใช่การยืนยันของ Microsoft) callback จะ log warning ทุกครั้งที่ผ่านด้วยวิธีนี้

ค่านี้ตั้งใน `.env` ของเครื่อง dev เท่านั้น (ค่า default ปิด) บน prod ห้ามเปิดโดยไม่ได้รับอนุมัติความเสี่ยงเป็นลายลักษณ์อักษร
และต้องตั้งใน config ของ prod เอง ไม่คัดลอก `.env` ไป

ผู้รับการ์ด: `send_card.py` ส่งแยกรายผู้รับ (owner และ admin ถ้ามีใน `routing_rule`) คนละ `event_id` ใครกดก่อนชนะ
คนที่สองได้ `REJECTED_STAMP` (`NOT_PENDING`) ส่วนคนเดิมกดซ้ำได้ `DUPLICATE_IGNORED`
`request_id` ประกอบเองเป็น `<source_key>:<routing_value>` (ไม่มี option `--request-id`)

หมายเหตุ: แถวใน `approval_log` ของคนที่กดทีหลังจะขึ้น `COMPLETED` แม้การกดนั้นไม่ถูกนำไปใช้ (เป็นการปิด audit)
ให้ดูผลจริงที่ `approval_status`
