# Secret Rotation Checklist

`.env` เก็บ credential จริงแบบ plaintext (ปกติสำหรับ local dev แต่ต้องถือว่า
"เห็นแล้ว = ควร rotate") ไฟล์นี้ไล่ว่าแต่ละตัวคืออะไร เสี่ยงยังไง และหมุนที่ไหน.

> สถานะ repo: ตรวจแล้ว **ไม่ใช่ git repo** และ `.gitignore` ครอบ `.env`/`*.env`
> (ยกเว้น `.env.example`) — secret จึงไม่หลุดเข้า git history ในเครื่องนี้.
> secret จริงอยู่ใน `.env` ไฟล์เดียว (ไม่พบใน source/log/output อื่น).

## สิ่งที่ต้องหมุน (เรียงตามความเสี่ยง)

| # | คีย์ใน .env | คืออะไร | ความเสี่ยงถ้าหลุด | หมุนที่ไหน |
|---|---|---|---|---|
| 1 | `AZURE_SQL_PASSWORD` | รหัส SQL login `sa` (สิทธิ์สูงสุด) | เข้าถึง/แก้/ลบทั้ง DB ได้ | SQL Server: `ALTER LOGIN sa WITH PASSWORD=...` หรือสร้าง login สิทธิ์จำกัดแทน sa |
| 2 | `POWER_AUTOMATE_FLOW_URL` (`sig=`) | ลายเซ็น HMAC ของ flow trigger | ใครมี URL ยิงส่งการ์ดได้ | Power Automate: regenerate trigger / ลบ-สร้าง flow trigger URL ใหม่ |
| 3 | `SP_CLIENT_SECRET` | client secret ของ app (Graph/SharePoint) | เข้าถึง SharePoint ตามสิทธิ์ app | Entra (Azure AD): App registrations > Certificates & secrets > สร้าง secret ใหม่ + ลบตัวเก่า |
| 4 | `CALLBACK_TOKEN` (legacy: ใช้เฉพาะ `legacy_callback/`) | Bearer token ของ callback endpoint เดิม | ใครมี token + เข้าถึง endpoint = approve/reject ได้ | ตั้งค่าใหม่เป็น token สุ่มยาว (เช่น `openssl rand -hex 32`) แล้วอัปเดตทั้ง .env และ header ใน Power Automate flow |

## ขั้นตอนแนะนำ

1. **ลด blast radius ของ DB ก่อน:** เลิกใช้ `sa` ในแอป — สร้าง SQL login เฉพาะ
   ที่มีสิทธิ์แค่ schema `approval` + ตาราง target ที่จำเป็น แล้วเปลี่ยน
   `AZURE_SQL_USER`/`AZURE_SQL_PASSWORD` เป็น login นั้น.
2. **เปิด TLS verify จริงถ้าทำได้:** ตอนนี้ `AZURE_SQL_TRUST_CERT=yes` ข้าม
   verify cert (เสี่ยง MITM ใน network). ถ้า server มี cert ที่ไว้ใจได้ ให้ตั้งเป็น
   `no` + ติดตั้ง CA ให้ถูก.
3. **(เฉพาะถ้ายังใช้ `legacy_callback/`) ตั้ง CALLBACK_TOKEN ให้แข็งแรง + ห้ามว่าง:** token ว่าง = callback ข้าม auth
   ทั้งหมด (fail-open). ใช้ค่าสุ่มยาว และยืนยันว่า production ตั้งค่าเสมอ.
4. **หมุน #2 และ #3** ตามตารางด้านบน แล้วอัปเดต `.env` ในทุกเครื่อง/สภาพแวดล้อม
   ที่ใช้งาน.
5. ยืนยันว่า `.env` ยังอยู่ใน `.gitignore` และไม่เคยถูก commit (ถ้าภายหลัง init git).

## หมายเหตุ

- `.env.example` ควรมีเฉพาะ key เปล่า/placeholder ไม่มีค่า secret จริง (ตรวจแล้วเป็นเช่นนั้น).
- เอกสาร/โค้ดอื่นไม่ควร hardcode token จริง — `legacy_callback/callback_tunnel_setup.md`
  ถูกแก้ให้ใช้ `<CALLBACK_TOKEN>` placeholder แล้ว.
