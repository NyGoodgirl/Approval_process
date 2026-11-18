# ตั้งค่า SharePoint List สำหรับกำหนด Data Owner / Admin

User แก้ owner/admin ของแต่ละบริษัทใน SharePoint List แล้ว job `sync_routing_from_sharepoint.py`
ตรวจสอบและเขียนเข้า `approval.routing_rule` วันละครั้ง (05:30 ก่อนรอบส่งการ์ด 06:00).
การแก้ไขจึงมีผลในรอบส่งการ์ดถัดไป ไม่มีผลทันที และไม่เกิดการเปลี่ยนคนกลางรอบ.

```
User แก้ List ──► sync (05:30) ──► ตรวจสอบ + หา Entra object id ──► routing_rule ──► ส่งการ์ด 06:00
                      └─► เขียน SyncStatus / SyncMessage กลับที่แถวใน List
```

## 1. List เดียว: `Approver Config` (ใน site เดียวกับ `SP_SITE_URL`)

สร้างอัตโนมัติด้วย `py scripts/setup_sharepoint_lists.py` (`--dry-run` เพื่อดูก่อน). รันซ้ำได้ ไม่ลบหรือทับของเดิม
สคริปต์สร้าง List และเติมแถวเริ่มต้นจาก `routing_rule` + `data/Companycode-name.xlsx`.
1 แถว = 1 บริษัทต่อ 1 source. ชื่อคอลัมน์ (internal name) ต้องตรงตามตารางนี้

| คอลัมน์ | ชนิด | ต้องกรอก | หมายเหตุ |
|---|---|---|---|
| `Source` | Choice | ใช่ | ค่าเดียวกับ `source_key` เช่น `HR_POSITION` |
| `Company` | Single line text | ใช่ | Company code เช่น `0740` |
| `CompanyName` | Single line text | ใช่ | ชื่อบริษัทเต็ม |
| `ShortName` | Single line text | ไม่บังคับ | ชื่อย่อ |
| `System` | Choice | ใช่ | `SAP` / `NON_SAP` |
| `DataOwnerEmail` | Single line text | ใช่ | อีเมลคนที่รับการ์ดและกดอนุมัติ (1 คน) |
| `AdminEmail` | Single line text | ไม่บังคับ | อีเมล admin กดแทน owner ได้ (ไม่ตั้ง = escalate ไม่ได้) |
| `Active` | Yes/No (default Yes) | ใช่ | ปิดการใช้งานแทนการลบแถว |
| `SyncStatus` | Single line text | ระบบเขียน | `OK` / `ERROR` |
| `SyncMessage` | Single line text | ระบบเขียน | เหตุผลถ้า ERROR |

กฎ: 1 แถวต่อคู่ (Source, Company), 1 owner และ 1 admin ต่อแถว, owner กับ admin ต้องเป็นคนละคน.
แนะนำให้ซ่อน `SyncStatus` / `SyncMessage` จากฟอร์มกรอก และให้ user แก้เฉพาะ 5 คอลัมน์แรก.
เปิด Versioning ของ List ไว้ (List settings → Versioning) เพื่อดูย้อนหลังว่าใครแก้อะไร.

## 2. สิทธิ์

- สิทธิ์แก้ `Approver Config` ให้เฉพาะกลุ่มที่รับผิดชอบ (ทีมคุณคุมอยู่แล้ว). การแก้ owner/admin
  คือการให้สิทธิ์อนุมัติ จึงอย่าเปิดให้ทุกคน

## 3. สิทธิ์ของ Entra app (`SP_CLIENT_ID`)

app เดิมที่ใช้ export ไฟล์ขึ้น SharePoint ใช้ต่อได้ ต้องเพิ่ม Application permission (แล้ว grant admin consent):

| Permission | ใช้ทำอะไร |
|---|---|
| `Sites.ReadWrite.All` (หรือ `Sites.Selected` + grant เฉพาะ site นี้ แนะนำ) | อ่าน List และเขียน SyncStatus กลับ |
| `User.Read.All` | หา object id และตรวจว่าบัญชียังเปิดใช้งาน (ต้องใช้เฉพาะ `SYNC_ENTRA_LOOKUP=1`) |

ถ้าไม่ให้สิทธิ์เขียน ใช้ `--no-writeback` ได้ (ไม่มี SyncStatus ใน List แต่ sync ยังทำงาน).

## 4. `.env`

```
SP_SITE_URL, SP_TENANT, SP_CLIENT_ID, SP_CLIENT_SECRET   # ชุดเดียวกับ export
SP_APPROVER_LIST=Approver Config
SYNC_ALLOWED_DOMAINS=metrosystems.co.th,scg.com           # ว่าง = ไม่จำกัดโดเมน
```

## 5. ติดตั้งและทดสอบ

1. สร้างตารางประวัติ: `py _apply_sql.py sql/migrate_routing_rule_history.sql`
2. ทดสอบแบบไม่เขียนอะไร: `py src/sync_routing_from_sharepoint.py --dry-run`
   (แสดง `[INSERT]`, `[UPDATE]`, `[DEACTIVATE]`, `[REJECT]` พร้อมเหตุผล)
3. รันจริง: `py src/sync_routing_from_sharepoint.py`
4. ลงทะเบียน task รายวัน: `scheduler\register_tasks.ps1` (task `ApprovalSyncConfigDaily` เวลา 05:30)

## 6. กฎที่ sync ใช้ตัดสิน (fail-closed)

แถวที่ไม่ผ่านจะ **ไม่แตะ `routing_rule`** (ใช้ค่าเดิมต่อ) และเขียนเหตุผลไว้ที่ `SyncMessage`:

- ไม่ระบุ Source/Company/CompanyName/System หรือไม่มี Owner (System ต้องเป็น SAP หรือ NON_SAP)
- Source ไม่อยู่ใน `source_registry`
- (Source, Company) ซ้ำกันใน List (ปฏิเสธทุกแถวที่ซ้ำ)
- อีเมลผิดรูปแบบ หรือโดเมนไม่อยู่ใน `SYNC_ALLOWED_DOMAINS`
- Owner = Admin
- หาบุคคลไม่เจอใน Entra หรือบัญชีถูกปิด (เฉพาะเมื่อ `SYNC_ENTRA_LOOKUP=1`)
- บริษัทใหม่ (ยังไม่มีใน `routing_rule`) ที่ไม่มีข้อมูลใน ODS ของ source นั้น (กันพิมพ์ company code ผิด
  และกันการ์ดว่าง) — user เพิ่มบริษัทใหม่เองได้ แต่ข้อมูลของบริษัทต้องเข้า ODS ก่อน
- System ต่างจากที่มีใน DB (SAP/NON_SAP เปลี่ยนไม่ได้หลังตั้งแล้ว เพราะเป็นตัวเลือกตารางปลายทาง
  `sap_target` / `non_sap_target` ต้องให้ผู้ดูแลย้ายข้อมูลเดิมและแก้ใน DB เอง)

`target_table` ของแต่ละบริษัทคำนวณจาก System เสมอ (SAP → `dbo.sap_target`, NON_SAP → `dbo.non_sap_target`)

ที่ผ่านแล้ว job จะเขียน `approver_upn`, `approver_object_id`, `admin_upn`, `admin_object_id`, ชื่อบริษัท,
`source_system` (SAP/NON_SAP จากคอลัมน์ System) และ `active` ลง `routing_rule` พร้อมบันทึกประวัติใน
`approval.routing_rule_history` (ใครแก้ใน List, ค่าเดิม/ค่าใหม่, เวลา).

## 7. ข้อควรรู้

- **ลบแถวใน List ไม่ได้ปิดสิทธิ์ให้อัตโนมัติ** (กันลบพลาด / List อ่านพลาดแล้วปิดทั้งระบบ). ให้ตั้ง `Active = No`
  แทน หรือรัน `--deactivate-missing` เมื่อตั้งใจจริง. job ปฏิเสธการรัน flag นี้ถ้า List ว่าง
- **โหมด UPN (`SYNC_ENTRA_LOOKUP=0`, ค่าเริ่มต้นของ POC):** ไม่ค้นหา Entra และไม่เก็บ object id
  เพราะอีเมลอนุมัติใน flow ปัจจุบันไม่บอกว่าใครกด callback จึงเทียบด้วยอีเมล (`CALLBACK_ALLOW_UPN_FALLBACK=1`)
  ไม่ต้องใช้สิทธิ์ `User.Read.All`
- **โหมด object id (`SYNC_ENTRA_LOOKUP=1`, สำหรับ prod):** เมื่อมี object id แล้ว callback จะเทียบ object id เท่านั้น
  Power Automate ต้องส่ง `responder_object_id` ของคนที่กดมาด้วย ไม่งั้นการกดทุกครั้งจะถูกปฏิเสธ
  และผู้อนุมัติต้องเป็นบัญชีใน tenant เดียวกัน (หรือ guest)
- **เปลี่ยน owner/admin ขณะมีการ์ด PENDING ค้าง:** คนใหม่ไม่ได้รับการ์ดใบเดิม และคนเก่ากดไม่ได้แล้ว
  job จะแจ้งเตือนใน log (`[WARN]`) ให้ resend ด้วยมือ. เพราะ sync รันก่อนรอบส่งการ์ด กรณีนี้จึงเกิดน้อย
- รหัส exit: `0` ปกติ, `1` มีแถวถูกปฏิเสธ (ดู SyncMessage), `2` ล้มเหลว (เช่น Graph เข้าไม่ได้)
