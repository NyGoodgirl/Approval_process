# Callback + ngrok tunnel — วิธีเปิดและทดสอบ (LEGACY)

> **เลิกใช้แล้ว: `callback_app.py` ไม่มี HTTP endpoint อีกต่อไป (เอกสารนี้ใช้ไม่ได้กับโค้ดปัจจุบัน)** ระบบรับผลอนุมัติผ่าน SharePoint List แทน (ไม่ต้องมี ngrok/tunnel และรองรับผู้อนุมัติต่าง tenant) ดู `docs/sharepoint_results_setup.md` เอกสารนี้เก็บไว้สำหรับช่วงเปลี่ยนผ่านเท่านั้น

เอกสารนี้รวมทุกอย่างที่ต้องทำเพื่อให้ Power Automate (PA) ยิงผล approve/reject
กลับมาเขียนลง DB ได้ — ผ่าน callback endpoint (`src/callback_app.py`) บนเครื่อง dev (mac) + ngrok static tunnel.
ลำดับขั้นของ endpoint (auth → validate → authz → claim → stamp) ดู `docs/flow_reference.md` Flow 2

> context: PA เป็น cloud, callback_app รันบน localhost — ต้องมี public tunnel เป็นทางเข้าจาก internet → เครื่องนี้.
> ใช้ ngrok **static domain** URL จึงคงที่ ตั้งใน PA ครั้งเดียว ทดสอบซ้ำได้ไม่ต้องแก้ URL อีก.
> บน prod ต้องย้าย callback ไปโฮสต์ถาวรบน HTTPS (ดู `docs/test_results_events.md` หัวข้อ 8.2)

---

## ค่าคงที่ของ setup นี้

| สิ่ง | ค่า |
|---|---|
| callback port (localhost) | `8080` |
| ngrok static domain | `<your-static-domain>.ngrok-free.dev` (ได้จาก ngrok dashboard) |
| callback endpoint (ที่ PA ต้องยิง) | `https://<your-static-domain>.ngrok-free.dev/approval/callback` |
| health check | `https://<your-static-domain>.ngrok-free.dev/health` → `{"status":"ok"}` |
| callback auth | `Authorization: Bearer <CALLBACK_TOKEN จาก .env>` |

> ngrok authtoken ตั้งไว้ในเครื่อง (`~/Library/Application Support/ngrok/ngrok.yml`) — เป็นความลับ, ผูกกับ ngrok account, ไม่เก็บใน repo.

---

## ✅ สิ่งที่ต้องทำ (ครั้งเดียว) — ฝั่ง Power Automate

1. เปิด flow ใน make.powerautomate.com → ไปที่ step **`Send_to_callback`**
2. ตั้ง URL ปลายทางเป็น `https://<your-static-domain>.ngrok-free.dev/approval/callback`
   ⚠️ ต้องมี path `/approval/callback` ต่อท้าย (ไม่ใช่ domain เปล่า)
3. ใส่ header `Authorization: Bearer <CALLBACK_TOKEN>` (ค่าต้องตรงกับ `CALLBACK_TOKEN` ใน `.env` ของเครื่องที่รัน callback — อย่า hardcode token จริงในเอกสาร)
4. ส่ง body เป็น JSON ตามนี้ (ฟิลด์บังคับ 6 ตัวแรก):

| ฟิลด์ | ความหมาย |
|---|---|
| `decision` | `APPROVE` / `REJECT` |
| `event_id` | จาก payload การ์ดของผู้รับคนนั้น (แต่ละผู้รับมี `event_id` ของตัวเอง) |
| `cycle_id`, `request_id`, `card_version` | จาก payload การ์ด |
| `responder_email` | อีเมล/UPN ของผู้กด (ต้องหน้าตาเป็นอีเมล) |
| `responder_object_id` | Entra object id ของผู้กด (ว่างได้ถ้าเปิดโหมด UPN) |
| `source_key`, `routing_value`, `context_json` | รับไว้ แต่ **callback ไม่เชื่อค่าจาก payload** — อ่าน scope จากแถว `approval_status` ของ (`cycle_id`, `request_id`) เอง; `context_json` ไม่ถูกเก็บ |

5. Save flow

ทำครั้งเดียวพอ — static domain ไม่เปลี่ยน แม้ปิด/เปิด tunnel ใหม่.

---

## 🔁 สิ่งที่ต้องทำทุกครั้งก่อนทดสอบ — ฝั่งเครื่อง mac

เปิด 2 process นี้ค้างไว้ (ปิด terminal/เครื่อง sleep = process ตาย ต้องเปิดใหม่ แต่ URL เท่าเดิม ไม่ต้องแตะ PA):

### 1) callback app (uvicorn) — รับผลจาก PA แล้วเขียน DB
```bash
DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
  CALLBACK_ALLOW_UPN_FALLBACK=1 \
  .venv/bin/python -m uvicorn callback_app:app \
  --app-dir src --host 0.0.0.0 --port 8080
```
- ต้องมี `DYLD_LIBRARY_PATH` ชี้ openssl@3 ไม่งั้น ODBC Driver 18 โหลด OpenSSL ไม่ได้ (เครื่องนี้ default เป็น OpenSSL 4 ที่ driver ไม่รองรับ)
- `CALLBACK_TOKEN` อ่านจาก `.env` (ตอน import). **token ว่าง = callback ปฏิเสธทุกคำขอด้วย HTTP 503** (fail-closed) ยกเว้นตั้ง `CALLBACK_ALLOW_NO_AUTH=1` โดยเจตนา (dev local เท่านั้น มี log เตือน)
- `CALLBACK_ALLOW_UPN_FALLBACK=1` จำเป็นเมื่อ `routing_rule` ไม่มี object id (ค่า `SYNC_ENTRA_LOOKUP=0` ที่ sync ใช้เป็น default) — ดู "การตรวจสิทธิ์ผู้กด" ด้านล่าง
- บน Windows: `run/callback.ps1 [-Port 8080]`

### 2) ngrok tunnel — เปิด public URL ชี้มาที่ port 8080
```bash
ngrok http --url=<your-static-domain>.ngrok-free.dev 8080
```

### 3) verify ว่าทะลุถึง callback
```bash
curl -s https://<your-static-domain>.ngrok-free.dev/health
# ควรได้: {"status":"ok"}
```

---

## 🧪 ขั้นตอนทดสอบ end-to-end (ส่งการ์ดจริง)

**เงื่อนไขก่อนเริ่ม**
- `POWER_AUTOMATE_FLOW_URL` ตั้งใน `.env`; การส่งจริง **ถึงกล่องจดหมาย/Teams ของ owner และ admin ตัวจริง** ใน `routing_rule` ของบริษัทที่เลือก
- บริษัทที่ใช้ทดสอบต้องมี `routing_rule.active = 1` (ตั้ง `Active = Yes` ใน SharePoint List แล้ว sync: `py scripts/sp_set_active.py --company <code> --yes` → `py src/sync_routing_from_sharepoint.py`)
  และ source ใน `source_registry` เป็น `active = 1` (ตรวจด้วย `py scripts/_show_company_state.py <source_key> <company>`)
- แหล่งทดสอบที่ใช้อยู่: `NON_SAP_UPPC` / บริษัท `6590` (non-SAP), `SAP_0740` / `0740` (SAP). `HR_POSITION` ถูกเลิกใช้แล้ว ใช้ไม่ได้
- รอบ (cycle) ที่ยังไม่มีการ์ดของบริษัทนั้น (1 บริษัท = 1 การ์ดต่อรอบ)

**ขั้นตอน**

1. เปิด callback + ngrok + ยืนยัน health ตอบ ok
2. ส่งการ์ด (approver ดึงจาก DB):
   ```bash
   DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
     .venv/bin/python src/send_card.py --source-key NON_SAP_UPPC --routing-value 6590 --cycle <YYYY-MM ที่ยังไม่มีการ์ดของบริษัทนี้>
   ```
   คาดหวัง: `[snapshot] CLONED — N แถว`, `ส่งการ์ดไป Power Automate แล้ว: OWNER (HTTP 202)` (และ `ADMIN` ถ้ามี admin) และ JSON ท้ายสุด `"status": "SUBMITTED"`
   แถว `approval_status` เป็น `PENDING` `card_version=1` (ส่งแยกรายผู้รับ คนละ `event_id`)
3. ผู้รับกด **Approve** หรือ **Reject** (ต้องเป็น owner หรือ admin ของบริษัทนั้น)
4. PA POST ผลกลับที่ tunnel → callback ตอบ `COMPLETED` และเขียน `approval_status`
5. ดู log ของ callback app ว่ามี `POST /approval/callback` เข้ามา

**ทดสอบ callback โดยไม่ผ่าน PA** (uvicorn local) — จำลองการกด:
```bash
# เปิด uvicorn ที่พอร์ต 8099 (หรือพอร์ตอื่น) แล้ว
.venv/bin/python scripts/_post_callback.py --source-key NON_SAP_UPPC --company 6590 --cycle <YYYY-MM> \
    --responder owner@example.com --decision APPROVE --url http://127.0.0.1:8099/approval/callback
# หรือ
.venv/bin/python scripts/_post_decision.py NON_SAP_UPPC:6590 <YYYY-MM> APPROVE --responder owner@example.com \
    [--no-token | --bad-token | --event-id ID | --card-version N] --url http://127.0.0.1:8099/approval/callback
```
`--responder` ต้องเป็น UPN ของ owner/admin ใน `routing_rule`. สคริปต์ใช้ `event_id` ที่เก็บในแถว `approval_status` (= ของผู้รับคนแรกของการส่งล่าสุด คือ owner);
จำลองผู้รับอีกคนให้ส่ง `--event-id` ใหม่ (event_id ใหม่ที่ไม่เคยใช้ผ่าน claim ได้ตามปกติ เพราะ callback ไม่ผูก event_id กับผู้รับ)
`_post_callback.py` ส่ง `responder_object_id` ว่าง ดังนั้นต้องเปิด `CALLBACK_ALLOW_UPN_FALLBACK=1` และ rule ต้องไม่มี object id; `_post_decision.py` ใช้ `waiting` (UPN ของ owner) เป็น `--responder` เริ่มต้น และ port เริ่มต้น `18765`
(ข้อความที่ `run/callback.ps1` พิมพ์ว่า `POST /callback` ผิด endpoint จริงคือ `/approval/callback`)

---

## ตรวจผลใน DB

```bash
DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib \
  .venv/bin/python run/_show_request.py NON_SAP_UPPC:6590 <YYYY-MM>   # ประวัติ request เดียว (<request_id> [cycle]): approval_status + approval_log + scan_load_log (เขียนผลลง _show_request_out.txt)
```
ดู `status` เปลี่ยนจาก `PENDING` → `APPROVED`/`REJECTED`, `responded_by`, `responded_at`, `responder_role` ถูกเติม, `action=RESPONDED`, `waiting=NULL`
และใน `approval_log` ได้แถว `COMPLETED` (กดแล้วถูกใช้) หรือ `IGNORED` (กดแล้วไม่เปลี่ยนอะไร เหตุผลอยู่ที่ `error_type`)

---

## ผลที่คาดหวังของแต่ละการกด (ตอบจาก callback)

| สถานการณ์ | response `status` | `approval_log` |
|---|---|---|
| owner/admin กดการ์ดใบล่าสุดที่ยัง PENDING และไม่หมดอายุ | `COMPLETED` | `COMPLETED` |
| `event_id` เดิมยิงซ้ำ | `DUPLICATE_IGNORED` | ไม่เพิ่มแถว |
| คนเดิมกดคำตัดสินเดิมบน card_version เดิมที่ถูกบันทึกไว้แล้ว (เช่น รอบก่อน stamp ผ่านแต่ `complete()` ล้ม HTTP 500 แล้ว PA retry) | `COMPLETED` + `note: already recorded` | `COMPLETED` |
| อีกคนกดหลังมีคนตัดสินแล้ว (หรือคนเดิมกดคำตัดสินอื่น/การ์ดอื่น) | `REJECTED_STAMP` reason `NOT_PENDING` | `IGNORED` (`error_type=NOT_PENDING`) |
| กดการ์ดใบเก่า (card_version ไม่ใช่ล่าสุด) | `REJECTED_STAMP` reason `STALE_CARD` | `IGNORED` |
| กดหลัง `expires_at` (แม้ job ยังไม่ sweep) | `REJECTED_STAMP` reason `EXPIRED` | `IGNORED` |
| ผู้กดไม่ใช่ owner/admin | `UNAUTHORIZED_RESPONDER` reason `NOT_OWNER_OR_ADMIN` | ไม่มีแถว |
| ไม่พบการ์ด / ไม่มี rule active | `UNAUTHORIZED_RESPONDER` reason `UNKNOWN_REQUEST` / `NO_ROUTING_CONFIG` | ไม่มีแถว |
| Bearer ผิด/ไม่มี | HTTP 401 | — |
| token ฝั่ง server ว่าง | HTTP 503 | — |

---

## troubleshooting

| อาการ | สาเหตุ / วิธีแก้ |
|---|---|
| PA run fail: host `...trycloudflare.com` resolve ไม่ได้ | tunnel เดิมตาย — ใช้ ngrok static domain แทน |
| callback ตอบ 401 | `Authorization: Bearer` ใน PA ไม่ตรง `CALLBACK_TOKEN` ใน `.env` (ต้องรีสตาร์ท uvicorn หลังแก้ `.env`) |
| callback ตอบ HTTP 503 `callback auth not configured` | `CALLBACK_TOKEN` ว่าง — callback ปฏิเสธทุกคำขอ (fail-closed). ตั้ง token หรือ (dev เท่านั้น) `CALLBACK_ALLOW_NO_AUTH=1` |
| `ERR_NGROK_105` ตอนเปิด ngrok | authtoken ผิด (ใช้ API key `rd_...` แทน authtoken) — เอา authtoken จริงจาก dashboard |
| ODBC: `OpenSSL library could not be loaded` | ลืมใส่ `DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` |
| DB login timeout | เครื่องเข้าไม่ถึง DB (`AZURE_SQL_SERVER`) — ต่อ VPN/วง network องค์กรก่อน |
| PA ตอบ 202 แต่ callback ไม่เข้า | 202 = PA รับ request; ดู PA run history ว่า step `Send_to_callback` fail ไหม |
| ทุกครั้งที่กดได้ `UNAUTHORIZED_RESPONDER` (`NOT_OWNER_OR_ADMIN`) | `routing_rule` ไม่มี object id และไม่ได้เปิด `CALLBACK_ALLOW_UPN_FALLBACK=1`; หรือ config มี object id แต่ flow ส่ง `responder_object_id` ว่าง/ไม่ตรง (Outlook approval ไม่บอกว่าใครกด) — ดูหัวข้อถัดไป |
| ได้ `UNAUTHORIZED_RESPONDER` (`NO_ROUTING_CONFIG`) ทั้งที่เคยกดได้ | `routing_rule` ของบริษัทนั้นถูกปิด (`Active = No` แล้ว sync) ระหว่างที่การ์ด PENDING ค้าง |
| HTTP 400 `event conflict` | `event_id` เดิมถูกใช้กับข้อมูลต่าง (`request_id`/`decision`/ผู้กด) — ปัจจุบัน `send_card.py` ส่งแยกรายผู้รับคนละ `event_id` อยู่แล้ว ถ้าเจอแปลว่า flow ใช้ `event_id` ผิดตัว |
| HTTP 400 `invalid payload: ValueError` | `event_id`/`request_id`/`cycle_id` ผิดรูปแบบ, `decision` ไม่ใช่ APPROVE/REJECT, `responder_email` ไม่ใช่อีเมล หรือ scope/object id ยาว/มี control char |
| HTTP 500 `processing failed` | stamp/complete ล้มหลัง claim — `approval_log` ถูกตั้ง `FAILED` (เก็บเฉพาะชื่อ exception) ยิง `event_id` เดิมซ้ำได้เพื่อ retry |
| กดซ้ำในอีเมลเดิมไม่มีอะไรเกิดขึ้น | ปุ่มอนุมัติของ Outlook ใช้ตอบได้ครั้งเดียว คำขอไม่ถึง callback เลย (ปลอดภัย แต่ไม่มีอีเมล [Not Recorded]) |

---

## การตรวจสิทธิ์ผู้กด (callback authz)

callback ตรวจว่าผู้กดคือ owner หรือ admin ใน `routing_rule` ที่ **active** (อ่านจาก `routing_rule` ผ่านแถว `approval_status`, ไม่ใช่จาก payload):

- ถ้า config **มี object id**: ต้องส่ง `responder_object_id` ที่ตรงกันเท่านั้น (UPN ตรงอย่างเดียวไม่ผ่าน) — โหมด prod (`SYNC_ENTRA_LOOKUP=1` ตอน sync)
- ถ้า config **ไม่มี object id**: เทียบ UPN ได้เฉพาะเมื่อตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1`
  ซึ่งยืนยันตัวตนอ่อนกว่า (อีเมลมาจาก flow ไม่ใช่การยืนยันของ Microsoft) callback จะ log warning ทุกครั้งที่ผ่านด้วยวิธีนี้
- ไม่ตรงทั้ง owner และ admin → `UNAUTHORIZED_RESPONDER` / `NOT_OWNER_OR_ADMIN`

ค่านี้ตั้งใน `.env` ของเครื่อง dev เท่านั้น (ค่า default ปิด) บน prod ห้ามเปิดโดยไม่ได้รับอนุมัติความเสี่ยงเป็นลายลักษณ์อักษร
และต้องตั้งใน config ของ prod เอง ไม่คัดลอก `.env` ไป

ผู้รับการ์ด: `send_card.py` ส่งแยกรายผู้รับ (owner เสมอ และ admin ถ้ามีใน `routing_rule`) คนละ `event_id` ใครกดก่อนชนะ
คนที่สองได้ `REJECTED_STAMP` (`NOT_PENDING`) ส่วนคนเดิมกดซ้ำได้ `DUPLICATE_IGNORED`. การ์ด escalate เดิม (ส่ง admin คนเดียวเป็น `card_version` ใหม่ ทำให้การ์ดใบเดิมของ owner เป็น `STALE_CARD`)
**เลิกใช้และลบโค้ดแล้ว** เพราะการ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว. `request_id` ประกอบเองเป็น `<source_key>:<routing_value>` (ไม่มี option `--request-id`)

แถวใน `approval_log` ของคนที่กดทีหลัง/ใบเก่า/หมดอายุ บันทึกเป็น `IGNORED` (ไม่ใช่ `COMPLETED`) โดยเหตุผลอยู่ที่ `error_type`
— ผลจริงของคำขอดูที่ `approval_status` (ดู `sql/migrate_approval_log_ignored.sql`)
