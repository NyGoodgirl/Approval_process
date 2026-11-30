# ตั้งค่า SharePoint List สำหรับกำหนด Data Owner / Admin

User แก้ owner/admin ของแต่ละบริษัทใน SharePoint List แล้ว job `sync_routing_from_sharepoint.py`
ตรวจสอบและเขียนเข้า `approval.routing_rule` วันละครั้ง (05:30 ก่อน expire/resend 06:00 และก่อนส่งการ์ดวันที่ 25 06:30).
การแก้ไขจึงมีผลในรอบส่งการ์ดถัดไป ไม่มีผลทันที และไม่เกิดการเปลี่ยนคนกลางรอบ.

```
User แก้ List ──► sync (05:30) ──► ตรวจ ──► หา source จาก Company + System ──► (ลงทะเบียน source ถ้ายังไม่มี)
                      │                                                         └─► upsert routing_rule (+ routing_rule_history)
                      └─► เขียน SyncStatus / SyncMessage กลับที่แถวใน List
```

## 1. List เดียว: `Approver Config` (ใน site เดียวกับ `SP_SITE_URL`)

**1 แถว = 1 บริษัท**. ไม่มีคอลัมน์ Source: ระบบหา source เองจาก `Company` + `System` (ดูหัวข้อ 2). ชื่อคอลัมน์ (internal name) ต้องตรงตามตาราง

| คอลัมน์ | ชนิด | ต้องกรอก | หมายเหตุ |
|---|---|---|---|
| `Company` | Single line text | ใช่ | Company code เช่น `0740` |
| `CompanyName` | Single line text | ใช่ | ชื่อบริษัทเต็ม |
| `ShortName` | Single line text | ไม่บังคับ | ชื่อย่อ |
| `System` | Choice | ใช่ | `SAP` / `NON_SAP` (เลือกตารางปลายทาง; เปลี่ยนไม่ได้หลังตั้งแล้ว) |
| `DataOwnerEmail` | Single line text | ใช่ | อีเมลคนที่รับการ์ดและกดอนุมัติ (1 คน) |
| `AdminEmail` | Single line text | ไม่บังคับ | อีเมล admin กดแทน owner ได้ (ไม่ตั้ง = ไม่มีการ์ดถึง admin) |
| `Active` | Yes/No (default Yes) | ใช่ | ปิดการใช้งานแทนการลบแถว (ค่าว่างตีความเป็น Yes) |
| `SyncStatus` | Single line text | ระบบเขียน | `OK` / `ERROR` |
| `SyncMessage` | Single line text | ระบบเขียน | `synced; Source=SAP_0250` หรือเหตุผลถ้า `ERROR` (ตัดที่ 250 ตัวอักษร) |

กฎ: 1 แถวต่อบริษัท, 1 owner และ 1 admin ต่อแถว, owner กับ admin ต้องเป็นคนละคน.
แนะนำให้ซ่อน `SyncStatus` / `SyncMessage` จากฟอร์มกรอก และให้ user แก้เฉพาะ 7 คอลัมน์แรก (`Company` ถึง `Active`).
เปิด Versioning ของ List ไว้ (List settings → Versioning) เพื่อดูย้อนหลังว่าใครแก้อะไร.

`target_table` ของ rule คำนวณจาก System เสมอ: `SAP` → `dbo.sap_target`, `NON_SAP` → `dbo.non_sap_target`

### สร้าง List และแถวตั้งต้น

- `py scripts/setup_sharepoint_lists.py [--dry-run]` สร้าง List + คอลัมน์ แล้วเติมแถวจาก `routing_rule` ที่มีอยู่ (ชื่อ/ชื่อย่อ/System จาก `data/Companycode-name.xlsx`)
  **ใช้ครั้งเดียวตอนสร้าง ไม่ควรรันซ้ำบน List ที่ใช้งานอยู่**: สคริปต์ปรับ `required`/`description` ของคอลัมน์เดิม, เติม ShortName ให้แถวเดิม,
  ลบคอลัมน์ Person เดิม (`DataOwner`, `Admin`) ถ้า List ว่าง และเพิ่มแถวของ rule ที่ยังไม่มีใน List
- `py scripts/sp_seed_companies.py --owner someone@example.com [--dry-run]` เพิ่มทุกบริษัทใน `data/Companycode-name.xlsx` ที่ยังไม่มีแถว
  เป็นแถว **ปิดอยู่ (`Active = No`)**; owner/admin ใช้ค่าคอลัมน์ `Data Owner` / `SS Admin` ของ xlsx ถ้ามี ไม่งั้นใช้ `--owner` (placeholder เพื่อไม่ให้ช่องบังคับว่าง)
  ไม่แก้/ไม่ลบแถวที่มี
- สคริปต์ช่วยจัดการแถว (เลือกแถวด้วยรหัสบริษัท; ทั้งหมดเขียนเฉพาะ List ไม่แตะ DB — ต้องรัน sync ต่อให้มีผล):

| สคริปต์ | ใช้ทำอะไร |
|---|---|
| `scripts/sp_add_company_row.py --company C --owner E [--admin E] [--inactive] [--dry-run]` | เพิ่ม 1 แถว (ชื่อ/System จาก xlsx; มีแถวแล้วไม่แก้) |
| `scripts/sp_set_active.py --company C --yes\|--no` (หรือ `--all-companies`) | ตั้ง Active |
| `scripts/sp_set_admin.py --company C --admin E` / `--clear` (หรือ `--all-companies`) | ตั้ง/ล้าง AdminEmail |
| `scripts/sp_delete_row.py --company C` หรือ `--item-id N` (`--yes` จึงลบจริง) | ลบแถว **ที่ปิดอยู่เท่านั้น** (ปฏิเสธถ้าแถวที่เลือก active). ไม่ปิด rule ใน DB ให้ |

## 2. sync หา source ให้เอง (ไม่มีช่อง Source)

`src/source_discovery.py` อ่านค่า `company_code` ที่มีจริงใน view ของ schema `hr` ที่ **ชื่อตามแบบแผนเท่านั้น**

| view | source | System | คอลัมน์ key |
|---|---|---|---|
| `hr.v_sap_<ตัวเลขรหัสบริษัท>` | `SAP_<รหัส>` | SAP | `personnel_number` |
| `hr.v_non_sap_<ชื่อ>` | `NON_SAP_<ชื่อตัวใหญ่>` | NON_SAP | `scg_employee_id` |

object อื่นใน `hr` (ตาราง `non_sap_*`/`sap_*` ที่ไม่มี view `v_*`, demo, `sap_no_company`, test view) ไม่ถูกเลือก.
ถ้า source นั้นยังไม่อยู่ใน `source_registry` จะ **ลงทะเบียนอัตโนมัติ** (layout `WIDE`) หลังตรวจว่าคอลัมน์ของ view ตรงกับตาราง snapshot/target ของระบบนั้น
(`src/source_registration.py`; ลงเฉพาะ source ที่แถวที่ผ่านการตรวจใช้จริง) ปิดการลงทะเบียนอัตโนมัติด้วย `--no-auto-register`.
view ที่ชื่อไม่ตรงแบบแผน ลงทะเบียนมือด้วย `scripts/register_wide_source.py` (ดู `docs/wide_layout.md`)

(โค้ด sync ยังอ่านคอลัมน์ `Source` ถ้ามีใน List และถือว่าเป็นการระบุ source ตรงๆ แต่ List ที่ระบบสร้างไม่มีคอลัมน์นี้และไม่ควรเพิ่ม)

## 3. สิทธิ์ของ Entra app (`SP_CLIENT_ID`)

app เดิมที่ใช้ export ไฟล์ขึ้น SharePoint ใช้ต่อได้ (Microsoft Graph app-only ด้วย client secret) ต้องเพิ่ม Application permission (แล้ว grant admin consent):

| Permission | ใช้ทำอะไร |
|---|---|
| `Sites.ReadWrite.All` (หรือ `Sites.Selected` + grant เฉพาะ site นี้ แนะนำ) | อ่าน List และเขียน SyncStatus กลับ |
| สิทธิ์สร้าง List บน site (เช่น `Sites.Manage.All` หรือ `Sites.Selected` ระดับ write/owner) | เฉพาะตอนรัน `setup_sharepoint_lists.py` |
| `User.Read.All` | หา object id และตรวจว่าบัญชียังเปิดใช้งาน (ต้องใช้เฉพาะ `SYNC_ENTRA_LOOKUP=1`) |

สิทธิ์อ่านอีเมลของ Person column (ถ้ามี) อ่านผ่าน `User Information List` ของ site. ถ้าไม่ให้สิทธิ์เขียน ใช้ `--no-writeback` ได้ (ไม่มี SyncStatus ใน List แต่ sync ยังทำงาน).
สิทธิ์แก้ `Approver Config` ให้เฉพาะกลุ่มที่รับผิดชอบ — การแก้ owner/admin คือการให้สิทธิ์อนุมัติ จึงอย่าเปิดให้ทุกคน

## 4. `.env`

```
SP_SITE_URL, SP_TENANT, SP_CLIENT_ID, SP_CLIENT_SECRET   # ชุดเดียวกับ export (ต้องใช้ Graph: SP_CLIENT_ID + SP_CLIENT_SECRET)
SP_APPROVER_LIST=Approver Config
SYNC_ALLOWED_DOMAINS=example.com,example.org              # ว่าง = ไม่จำกัดโดเมน (คั่นด้วย ,)
SYNC_ENTRA_LOOKUP=0                                       # 0 = UPN เท่านั้น (default), 1 = หา object id ใน Entra
```

## 5. ติดตั้งและทดสอบ

1. สร้างตารางประวัติ: `py _apply_sql.py sql/migrate_routing_rule_history.sql` (ผลเขียนลง `_apply_out.txt`)
2. ทดสอบแบบไม่เขียนอะไร: `py src/sync_routing_from_sharepoint.py --dry-run`
   (แสดง `[REJECT]`, `[REGISTER]`, `[INSERT]`, `[UPDATE]`, `[DEACTIVATE]`; ไม่เขียน DB และไม่เขียนสถานะกลับ List)
3. รันจริง: `py src/sync_routing_from_sharepoint.py` (flag: `--no-writeback`, `--no-auto-register`, `--deactivate-missing`)
4. ลงทะเบียน task รายวัน: `scheduler\register_tasks.ps1` (task `ApprovalSyncConfigDaily` เวลา 05:30)

## 6. กฎที่ sync ใช้ตัดสิน (fail-closed)

แถวที่ไม่ผ่านจะ **ไม่แตะ `routing_rule`** (ใช้ค่าเดิมต่อ) และเขียนเหตุผลไว้ที่ `SyncMessage` (`SyncStatus = ERROR`):

- ไม่ระบุ Company / CompanyName / Data Owner, หรือ System ไม่ใช่ `SAP`/`NON_SAP`
- **หา source ไม่ได้:** ไม่พบข้อมูลบริษัทนั้นในตาราง/view ของระบบนั้นใน `hr` (พิมพ์รหัสผิด, เลือก System ผิด, หรือข้อมูลยังไม่เข้า);
  พบในหลาย source (ข้อความในโค้ดบอกให้ "ระบุ Source ในแถวนี้เอง" แต่ List ที่ระบบสร้างไม่มีคอลัมน์ Source จึงแก้ได้ที่ข้อมูล/ชื่อ view ใน `hr` เท่านั้น);
  source ที่หาเจอถูกปิดใน `source_registry` (`active = 0`); ยังไม่ลงทะเบียนและปิดการลงทะเบียนอัตโนมัติ;
  หรือลงทะเบียนอัตโนมัติไม่ได้เพราะคอลัมน์ของ view ไม่ตรงกับตาราง snapshot/target (ข้อความระบุคอลัมน์ที่ต่าง)
- Company ซ้ำกันใน List (ปฏิเสธทุกแถวที่ซ้ำ). โค้ดเทียบคู่ (Source ที่หาได้, Company) หลังหา source แล้ว ดังนั้นแถวที่ Company เดียวกันและ System เดียวกันถูกปฏิเสธทั้งคู่
  (ข้อความ `มีแถว Company ซ้ำใน List`); แถว Company เดียวกันแต่ System ต่างกันที่ resolve ไปคนละ source จะไม่ถูกจับว่าซ้ำ แต่ถ้า System ต่างจากที่มีใน DB จะติดกฎ System เปลี่ยนไม่ได้
- อีเมลผิดรูปแบบ หรือโดเมนไม่อยู่ใน `SYNC_ALLOWED_DOMAINS`
- Owner = Admin (เทียบแบบไม่สนตัวพิมพ์)
- หาบุคคลไม่เจอใน Entra หรือบัญชีถูกปิด (เฉพาะเมื่อ `SYNC_ENTRA_LOOKUP=1`)
- บริษัทใหม่ (ยังไม่มีใน `routing_rule`) ที่ไม่มีข้อมูลใน ODS ของ source นั้น (บริษัทที่หา source ได้จาก view มีข้อมูลโดยนิยามอยู่แล้ว)
- System ต่างจากที่มีใน DB (SAP/NON_SAP เปลี่ยนไม่ได้หลังตั้งแล้ว เพราะเป็นตัวเลือกตารางปลายทาง
  `sap_target` / `non_sap_target` ต้องให้ผู้ดูแลย้ายข้อมูลเดิมและแก้ใน DB เอง)

แถวที่ผ่านแล้ว job เขียนลง `routing_rule`: `approver_upn`, `approver_object_id`, `admin_upn`, `admin_object_id` (object id เป็น NULL ในโหมด UPN), ชื่อบริษัท/ชื่อย่อ,
`source_system` (จากคอลัมน์ System), `target_table`, `active` พร้อมบันทึกประวัติใน `approval.routing_rule_history`
(ชนิดการเปลี่ยน INSERT/UPDATE/DEACTIVATE, ค่าเดิม/ค่าใหม่, ใครแก้ใน List, `sp_item_id`, เวลา) ใน transaction เดียว (ล้ม = rollback ทั้งชุด).
`SyncMessage` = `synced; Source=<source_key>` เมื่อ source ถูกหาอัตโนมัติ (แถวที่ระบุ Source เองจะเป็น `synced`).
แถว `Active = No` ที่ผ่านการตรวจก็ถูก sync (rule ถูกสร้างเป็น `active = 0`) และจะเขียนสถานะกลับเมื่อค่าเปลี่ยนเท่านั้น

## 7. ข้อควรรู้

- **ลบแถวใน List ไม่ได้ปิดสิทธิ์ให้อัตโนมัติ** (กันลบพลาด / List อ่านพลาดแล้วปิดทั้งระบบ). ให้ตั้ง `Active = No`
  แทน หรือรัน `--deactivate-missing` เมื่อตั้งใจจริง (ปิดเฉพาะ source ที่มีแถวผ่านการตรวจในรอบนั้น; ปฏิเสธการรัน (exit 2) ถ้า List ว่าง)
- **ปิดบริษัทจริง (ข้อมูลใน target ถูกมาร์ค DELETED):** `Active = No` ไม่ทำให้ข้อมูลเปลี่ยน. ต้องตั้ง `routing_rule.closed_from_cycle` ด้วย SQL **ขณะ rule ยัง active**
  รันงานปิด (`scan_unified` ของรอบนั้น หรือ `unified_load.py --closures`) จนได้ผล `CLOSED` แล้วจึงตั้ง `Active = No` — ดู `docs/wide_layout.md` หัวข้อ 11
- **ตั้ง `Active = No` ขณะมีการ์ด PENDING ค้าง:** `callback_app` ปฏิเสธผลที่กดด้วย `NO_ROUTING_CONFIG` (rule ไม่ active) และ `expire_and_resend`/`resubmit_card`
  ส่งการ์ดต่อไม่ได้ (`send_card` ตอบ "ไม่พบ config") (บันทึก error; การ์ดที่หมดอายุแล้วค้าง `EXPIRED`)
- **การตรวจสิทธิ์ผู้กด:** `callback_app.py` เทียบ `responder_email` ที่ PA เขียนลง List `ApprovalLog` กับ `approver_upn` / `admin_upn` ใน `routing_rule` เท่านั้น
  (รองรับผู้อนุมัติต่าง tenant) ไม่ใช้ object id และไม่มี token/HTTP แล้ว ตัวแปร `CALLBACK_*` เลิกใช้
- **โหมด UPN (`SYNC_ENTRA_LOOKUP=0`, ค่าเริ่มต้น):** sync ไม่ค้นหา Entra และไม่เก็บ object id ไม่ต้องใช้สิทธิ์ `User.Read.All`
- **โหมด object id (`SYNC_ENTRA_LOOKUP=1`):** sync หา object id และตรวจว่าบัญชียังเปิดใช้งาน แล้วเก็บใน `routing_rule`
  ค่านี้ใช้ตรวจบัญชีตอน sync เท่านั้น ไม่มีผลกับการตรวจสิทธิ์ตอนกดอนุมัติ
- **เปลี่ยน owner/admin ขณะมีการ์ด PENDING ค้าง:** คนใหม่ไม่ได้รับการ์ดใบเดิม และคนเก่ากดไม่ได้แล้ว (`callback_app` อ่านสิทธิ์จาก `routing_rule` ตอนประมวลผลผลที่กด)
  job จะแจ้งเตือนใน log (`[WARN]`) ให้ resend ด้วยมือ (`run/_manual_resend.py`). เพราะ sync รันก่อนรอบส่งการ์ด กรณีนี้จึงเกิดน้อย
- เพิ่มบริษัทใหม่: ข้อมูลของบริษัทต้องเข้า `hr` (และมี view ตามแบบแผน) ก่อน ไม่งั้นแถวถูกปฏิเสธ — ดู `docs/wide_layout.md` หัวข้อ 5 และ 11
- รหัส exit: `0` ปกติ, `1` มีแถวถูกปฏิเสธ (ดู SyncMessage; `--dry-run` ก็คืน 1 เมื่อมีแถวถูกปฏิเสธ), `2` ล้มเหลว (เช่น Graph เข้าไม่ได้, หรือ `--deactivate-missing` แต่ List ว่าง)
- ลำดับในโค้ด: อ่าน List → หา source ของแถวที่เว้น Source → ตรวจแถว (`validate_items`) → ตรวจ System เปลี่ยน → ตรวจบริษัทใหม่ว่ามีข้อมูล → วางแผน INSERT/UPDATE/DEACTIVATE
  → (ไม่ใช่ dry-run) ลงทะเบียน source ใหม่ (commit แยก) → เขียน `routing_rule` + `routing_rule_history` ใน transaction เดียว → เขียน `SyncStatus`/`SyncMessage` กลับ (เฉพาะแถวที่ค่าเปลี่ยน; เขียนกลับล้มไม่ทำให้ sync ล้ม)
