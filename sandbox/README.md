# Sandbox — ทดสอบวงจร cross-tenant (MSC → SCG → callback MSC)

จำลองวงจร approval ข้าม tenant **แบบ (C) สอง flow สองฝั่ง** ได้ครบในเครื่อง โดย
**ไม่ต้องมี Power Automate/Teams จริง และไม่ต้องต่อ Azure SQL** (เครื่อง mac นี้ไม่มี ODBC driver).

```
Tenant A (MSC)                               Tenant B (SCG)
──────────────                               ──────────────
Flow A1 สร้างการ์ด (build_payload จริง)
   │ webhook ข้าม tenant (จำลองในเครื่อง)
   ▼
                                     ผู้รับ natthawu@scg.com เห็นการ์ด
                                     กด Approve / Reject
   Flow A2 รับผล ◄── webhook กลับ ────────────┘
   (mock_callback_server)
```

## ไฟล์

| ไฟล์ | บทบาท |
|---|---|
| `mock_callback_server.py` | ฝั่ง **MSC Flow A2 (รับผล)** — endpoint `/approval/callback` ใช้ `ApprovalDecision.validate()` ตัวจริง + auth Bearer จริง แต่ **ข้ามเขียน DB** (log ลงไฟล์แทน) |
| `simulate_scg_approve.py` | ฝั่ง **SCG** — สร้างการ์ดด้วย `card_builder.build_payload` ตัวจริง, จำลองผู้รับกดปุ่ม, ยิงผลกลับ callback |
| `callback_received.log.jsonl` | log ผล decision ทุกครั้งที่ callback รับ (สร้างอัตโนมัติ) |

> โค้ดที่เป็น "ของจริง" ที่ถูกทดสอบ: `card_builder.build_payload` (ปั้นการ์ด + ปุ่ม + data),
> `audit_store.ApprovalDecision.validate` (validate payload), logic auth Bearer เดียวกับ `callback_app`.
> ส่วนที่ mock คือ persistence (Azure SQL) — แทนด้วย in-memory guard + ไฟล์ log.

## วิธีรัน

เปิด 2 เทอร์มินัล:

**เทอร์มินัล 1 — เปิด callback server (ค้างไว้):**
```bash
python3 sandbox/mock_callback_server.py --port 8080
# --no-auth เพื่อข้ามตรวจ Bearer (debug)
```

**เทอร์มินัล 2 — จำลองการกดปุ่มฝั่ง SCG:**
```bash
python3 sandbox/simulate_scg_approve.py --decision APPROVE
python3 sandbox/simulate_scg_approve.py --decision REJECT --comment "ข้อมูลไม่ครบ"
python3 sandbox/simulate_scg_approve.py --decision APPROVE --duplicate   # ทดสอบ idempotency
```

ดูผลรวมที่ callback รับทั้งหมด:
```bash
curl -s http://localhost:8080/log | python3 -m json.tool
```

## ผลการทดสอบที่ยืนยันแล้ว

| สถานการณ์ | ผลลัพธ์ callback |
|---|---|
| กด Approve | `COMPLETED` (decision=APPROVE) |
| กด Reject (มี comment ไทย) | `COMPLETED` (decision=REJECT) |
| Bearer token ผิด | `401 UNAUTHORIZED` |
| ยิง event เดิมซ้ำ | `DUPLICATE_IGNORED` (idempotency) |
| decision ไม่ถูกต้อง (เช่น MAYBE) | `400 INVALID_PAYLOAD` |

## ขั้นต่อไป (ต่อ tenant จริง)

Sandbox นี้พิสูจน์ "ขากลับ" (logic ฝั่งเรา) แล้ว ส่วนที่เหลือต้องสร้างบน Power Automate portal
(สร้างจากในเครื่องนี้ไม่ได้):

1. **Flow A1 (MSC)** — trigger `When an HTTP request is received` = `POWER_AUTOMATE_FLOW_URL`
   ใน `.env` → action `HTTP` POST payload ต่อไปยัง Flow B1 (SCG).
2. **Flow B1 (SCG)** — trigger HTTP → `Post adaptive card to a user` ให้ `natthawu@scg.com`
   (เป็น user ปกติใน SCG จึงไม่ติดข้อจำกัด guest/B2B license).
3. **Flow A2 (MSC)** — รับผลที่ SCG ยิงกลับ → POST ไป callback endpoint ตัวจริง
   (`run/callback.ps1` → `src/callback_app.py`) พร้อม header `Authorization: Bearer <CALLBACK_TOKEN>`.
   ตอน deploy จริงต้อง expose endpoint ออกเน็ต (cloudflared/ngrok) และเครื่องนั้นต้องมี
   ODBC Driver 18 + ต่อ SQL `10.200.178.37` ได้.

callback payload ที่ Flow A2 ต้องยิง (ตรงกับ `callback_app.CallbackPayload`):
```json
{
  "decision": "APPROVE",
  "event_id": "<จากปุ่มการ์ด>",
  "cycle_id": "2026-11",
  "request_id": "SANDBOX-SCG",
  "card_version": 1,
  "responder_email": "natthawu@scg.com",
  "responder_object_id": "<entra oid ผู้กด; ว่างได้ถ้าเปิด CALLBACK_ALLOW_UPN_FALLBACK=1>",
  "context_json": "<จากปุ่มการ์ด>",
  "source_key": "HR_POSITION",
  "routing_value": "1000"
}
```
