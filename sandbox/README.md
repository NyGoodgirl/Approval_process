# sandbox/ — สคริปต์ทดสอบและตรวจสอบ

โฟลเดอร์นี้เก็บสคริปต์ที่ใช้ตรวจระบบนอกชุด `tests/`: ตรวจเส้นทาง WIDE กับ Azure SQL จริง, ตรวจ guard เฉพาะจุด, และจำลองฝั่ง callback โดยไม่ใช้ DB
ลำดับรัน ข้อมูลที่ใช้/ล้าง ผลที่คาด และรายการสคริปต์ที่ใช้ไม่ได้แล้ว อยู่ที่ **`sandbox/TEST_LADDER.md`** (เอกสารหลักสำหรับเขียน test case)

macOS ต้อง `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` ก่อนรันสคริปต์ที่ต่อ DB; ใช้ `.venv/bin/python` (Windows: `py`)

## ไฟล์ในโฟลเดอร์

| ไฟล์ | ใช้ทำอะไร | DB จริง | ส่งการ์ดจริง | cleanup | สถานะ |
|---|---|---|---|---|---|
| `_verify_wide_flow.py --shape non_sap\|sap` | 29 checks ต่อ shape: clone, merge, เปลี่ยน/ลบ, export read, monthly snapshot, retention, closure, `send_monthly` ข้ามบริษัทปิด; ใช้ source `__WIDE_TEST_*` ของตัวเอง cycle `2096-01..03` | เขียน | ไม่ | ใช่ (ตอนเริ่มและจบ) | ใช้ได้ (ตรวจ 2026-11-19: 29/29 ทั้งสอง shape) |
| `_verify_excel_export.py` | 19 checks ของไฟล์ Excel ปุ่ม View (ซ่อนคอลัมน์, `EXPORT_HIDE_COLUMNS`, สูตร `=`) ในหน่วยความจำ ไม่อัปโหลด | อ่านอย่างเดียว | ไม่ | ไม่ต้อง | ใช้ได้ (19/19) ต้องมีการ์ด/snapshot `NON_SAP_UPPC`/`6590`/`2026-11` 111 แถวอยู่ก่อน |
| `_verify_resend_guard.py` | 3 checks: `register_send(expected_card_version)` กันเขียนทับ APPROVED | เขียนชั่วคราว | ไม่ | ใช่ (`zzguardtest`) | ใช้ได้ (3/3) |
| `_verify_escalate_race.py` | 3 checks: owner approve แทรกระหว่าง escalate (legacy, เลิกใช้ในระบบจริง) แล้ว APPROVED ไม่หาย | เขียนชั่วคราว | ไม่ | ใช่ (`zzescrace`) | ใช้ได้ (3/3) |
| `_verify_unique_index.py` | มี `UX_status_one_card_per_company` และบล็อกการ์ดซ้ำของบริษัทเดียวกัน | เขียนแล้ว rollback | ไม่ | rollback เสมอ | ใช้ได้ (PASS) exit 0 เสมอ ให้อ่านบรรทัด `ผล:` |
| `mock_callback_server.py` | ฝั่งรับผลแบบ stdlib ไม่ต่อ DB: ตรวจ Bearer + `ApprovalDecision.validate` + idempotency/latest-card ใน memory; log ลง `callback_received.log.jsonl` (gitignore) | ไม่ | ไม่ | ไฟล์ log สะสม | ใช้ได้ ไม่ใช่ callback จริง (ไม่ตรวจ owner/admin) |
| `simulate_scg_approve.py` | ปั้นการ์ดด้วย `card_builder.build_payload` ค่าปลอม แล้วยิงผลกดปุ่มไป `--callback-url` | ไม่ | ไม่ | - | ใช้ได้กับ mock เท่านั้น (callback จริงตอบ `UNKNOWN_REQUEST`) |
| `probe_callback.py` | ยิง callback 1 ครั้ง (`--no-token` ทดสอบ 401, `--print-curl` พิมพ์ curl ให้ flow) | ไม่ | ไม่ | - | ใช้ได้ (กับ callback จริงได้ 200 `UNAUTHORIZED_RESPONDER` = เข้าถึงได้ + auth ผ่าน) |
| `_seed_and_preview.py` / `_seed_cleanup.py` | seed ข้อมูลปลอมของ `SEED_SRC_A` แล้วแสดง query "approve หรือยัง / load หรือยัง"; cleanup คู่กัน | เขียน | ไม่ | ต้องรัน `_seed_cleanup.py` เอง | ใช้ได้ ไม่ทดสอบโค้ดระบบ ถ้าลืม cleanup `send_monthly` จะหยิบ `SEED_SRC_A` |
| `test_write.py` | ตรวจสิทธิ์เขียน SharePoint ของ Service Principal (โฟลเดอร์/ไฟล์/list ชั่วคราว) | ไม่ (เขียน SharePoint) | ไม่ | ใช่ (`--keep` เก็บไว้) | ใช้ได้ ต้องมี `SP_*` ใน `.env` |
| `demo_snapshot_keep.py` | demo VP แบบ source `HR_POSITION` / บริษัท `DEMO9` ไม่ลบข้อมูล | - | - | ไม่มี | **ใช้ไม่ได้** (`HR_POSITION` เลิกใช้: merge ได้ `NO_CONFIG`, query ท้ายสคริปต์อ้างคอลัมน์ของตารางแบบเดิม) |
| `cleanup_demo9.py` | ลบของค้างของ `DEMO9` จาก `demo_snapshot_keep.py` | ลบ | ไม่ | - | ใช้ได้เฉพาะล้างของค้าง |

## stack จำลอง callback (ไม่ใช้ DB)

```
terminal 1:  .venv/bin/python sandbox/mock_callback_server.py --port 18099      # --no-auth ข้ามตรวจ Bearer
terminal 2:  .venv/bin/python sandbox/simulate_scg_approve.py --callback-url http://localhost:18099/approval/callback --decision APPROVE
             .venv/bin/python sandbox/simulate_scg_approve.py --callback-url ... --decision REJECT --comment "ข้อมูลไม่ครบ"
             .venv/bin/python sandbox/simulate_scg_approve.py --callback-url ... --duplicate        # ยิง event เดิมซ้ำ
             .venv/bin/python sandbox/probe_callback.py --url http://localhost:18099/approval/callback [--no-token]
ดู log:      curl -s http://localhost:18099/log
```
default พอร์ตของ mock และ `--callback-url` คือ `8080` (`/approval/callback`); `GET /health` -> `{"status":"ok"}`

| สถานการณ์ | ผลจาก mock |
|---|---|
| กด Approve / Reject | HTTP 200 `COMPLETED` (ตรวจ 2026-11-19: APPROVE ผ่าน) |
| Bearer ผิดหรือไม่มี | HTTP 401 `{"status":"UNAUTHORIZED","detail":"bad bearer token"}` (callback จริงตอบ `{"detail":"unauthorized"}`) |
| ยิง `event_id` เดิมซ้ำ | `DUPLICATE_IGNORED` |
| `decision` ไม่ถูกต้อง (เช่น `MAYBE`) | HTTP 400 `INVALID_PAYLOAD` |

mock ใช้ logic จริงเฉพาะ `card_builder.build_payload` และ `audit_store.ApprovalDecision.validate` ส่วนการเขียนสถานะเป็น in-memory ต่างจาก `src/callback_app.py` ที่ตรวจสิทธิ์จาก `routing_rule`, claim ใน `approval_log` และ stamp `approval_status` ใน DB
ทดสอบ callback จริง: `tests/test_callback_endpoint.py` (in-process) หรือเปิด `python -m uvicorn callback_app:app --app-dir src --host 127.0.0.1 --port <พอร์ตว่าง>` แล้วยิงด้วย `scripts/_post_decision.py` / `scripts/_post_callback.py` (ดู `sandbox/TEST_LADDER.md` ชั้น 6 และ `docs/callback_tunnel_setup.md`)

payload ที่ flow ต้องยิงกลับ (ตรงกับ `callback_app.CallbackPayload`; บังคับ 6 ฟิลด์แรก):
```json
{
  "decision": "APPROVE",
  "event_id": "<จาก payload การ์ดของผู้รับคนนั้น>",
  "cycle_id": "2026-11",
  "request_id": "NON_SAP_UPPC:6590",
  "card_version": 1,
  "responder_email": "<UPN ของผู้กด>",
  "responder_object_id": "<Entra oid ผู้กด; ว่างได้เมื่อเปิด CALLBACK_ALLOW_UPN_FALLBACK=1>",
  "source_key": "NON_SAP_UPPC",
  "routing_value": "6590",
  "context_json": "{}"
}
```
callback จริงไม่เชื่อ `source_key`/`routing_value`/`context_json` จาก payload: อ่าน scope จากแถว `approval_status` ของ (`cycle_id`, `request_id`) เอง

## ข้อควรรู้

- ทุกสคริปต์ที่เขียน DB ใช้ key เฉพาะของตัวเองและลบตอนจบ แต่เป็นตารางเดียวกับของจริง อย่ารันพร้อม scheduler หรือพร้อมชุด `tests/` (cycle `2096` ชนกับ `tests/test_scan_unified.py`)
- ไม่มีสคริปต์ในโฟลเดอร์นี้ยิง Power Automate ดังนั้นไม่มีการ์ดไปถึงใคร (การส่งจริงอยู่ที่ `send_card.py` / `send_monthly.py` ดู TEST_LADDER ชั้น 7)
- การทดสอบ end-to-end ในอดีตกับ admin ข้าม tenant ใช้ flow เดียวใน tenant MSC ส่งอีเมล Outlook (ไม่ใช่การ์ด Teams ที่ sandbox นี้จำลอง) ผลอยู่ที่ `docs/test_results_events.md`
