# legacy_callback — ทางรับผลอนุมัติแบบ HTTP เดิม (เก็บไว้ใช้เมื่อจำเป็น)

ระบบหลักรับผลอนุมัติผ่าน SharePoint List `ApprovalLog` โดย `src/callback_app.py` (task ทุก 30 นาที) ไม่ต้องใช้โฟลเดอร์นี้
โฟลเดอร์นี้เก็บทางเดิมที่ Power Automate ยิง POST เข้า Python (ผ่าน ngrok/tunnel) ไว้ใช้เมื่อจำเป็น scheduler ไม่เรียกไฟล์เหล่านี้

| ไฟล์ | หน้าที่ |
|---|---|
| `callback_http_app.py` | FastAPI `POST /approval/callback` ตัวเดิม (ต้องมี `CALLBACK_TOKEN` ใน `.env`) |
| `callback.ps1` | เปิด uvicorn: `.\legacy_callback\callback.ps1` |
| `callback_tunnel_setup.md` | วิธีเปิด ngrok + ตั้ง PA |
| `test_callback_http.py` | เทสต์ของ endpoint เดิม (ต่อ Azure SQL จริง ไม่อยู่ใน `tests/_run_all.py`) |
| `mock_callback_server.py`, `simulate_scg_approve.py`, `probe_callback.py`, `_post_callback.py`, `callback_received.log.jsonl` | เครื่องมือจำลอง/ตรวจ callback |

ข้อแตกต่างจากทางใหม่: ทางนี้เทียบสิทธิ์ด้วย Entra object id (หรือ UPN เมื่อตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1`) ซึ่งใช้กับผู้อนุมัติต่าง tenant ไม่ได้ และต้องมี URL สาธารณะ
ทางเดิมและทางใหม่ใช้ตาราง `approval_status`/`approval_log` ชุดเดียวกัน และ `event_id` เดียวกันถูกกันซ้ำให้ทั้งสองทาง
