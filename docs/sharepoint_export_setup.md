# Export ขึ้น SharePoint (ปุ่ม "View records / query") — วิธีตั้งค่า

ตอนส่งการ์ด `send_card` จะ export ข้อมูลจาก snapshot (ชุดเดียวกับที่ผู้อนุมัติเห็น: แถวของ `card_version` ล่าสุดใน
`approval.approval_snapshot_<non_sap|sap>`) เป็นไฟล์ Excel อัปขึ้น SharePoint แล้วใส่ลิงก์ในปุ่ม **View records / query** บนการ์ด
ลำดับใน `send_card`: clone snapshot → export → ส่งการ์ด (export อ่านจาก snapshot ที่เพิ่ง clone ไม่ใช่ `hr` สด)

```
{SP_SITE_URL}/{SP_DOC_LIBRARY}/{SP_ROOT_FOLDER}/{cycle}/{source_key}_{routing_value}_{cycle}.xlsx
ตัวอย่าง: .../Approval_Exports/2026-11/NON_SAP_UPPC_6590_2026-11.xlsx
```

ชื่อโฟลเดอร์/ไฟล์แต่ละส่วนต้องเป็น `A-Za-z0-9._-` (ขึ้นต้นด้วยตัวอักษร/ตัวเลข ยาว ≤ 64) ไม่งั้น export ล้ม (การ์ดยังส่ง). ไฟล์มี sheet เดียว `records`
(หัวตารางตัวหนา + freeze แถวแรก) เรียงตาม `business_key` คอลัมน์แรกคือ `company_code` ตามด้วยคอลัมน์ข้อมูลที่ไม่ถูกซ่อน

## พฤติกรรม

| สถานการณ์ | ผล |
|---|---|
| export สำเร็จ | การ์ดมีปุ่ม View ชี้ไปไฟล์จริง |
| export ล้ม (ยังไม่ตั้งค่า / login ไม่ได้ / SharePoint error) | **ยังส่งการ์ดตามปกติ แต่ไม่มีปุ่ม View** + พิมพ์ `[WARN]` ที่ stderr (ไม่ใส่ลิงก์หลอก) |
| `--dry-run` | แผนล้วน ไม่ export (พิมพ์แค่ชื่อไฟล์ที่จะ export) |
| `--no-send` | ไม่ export (ค่าอัตโนมัติ) |
| `--no-export-view` หรือ `SP_EXPORT_ENABLED=0` | ไม่ export (ไม่มีปุ่ม View) |
| `--export-view` | บังคับ export แม้เป็น `--no-send` |

ใช้กับทุกเส้นทางที่ส่งการ์ด (ผ่าน `send_card` ทั้งหมด): ส่งครั้งแรก (`send_monthly`), resend (`expire_and_resend`), `resubmit_card`, manual resend (escalate เลิกใช้ เหลือใช้มือเท่านั้น)
ไฟล์ของ (source, cycle, company) เดียวกันถูกเขียนทับด้วยข้อมูลของ snapshot `card_version` ล่าสุดเสมอ (ชื่อไฟล์ไม่มี version)
`--dry-run` ของ `send_card` / `expire_and_resend` / `resubmit_card` / `_manual_resend.py` เป็นแผนล้วน ไม่ export. `--no-send` เรียก `send_card(dry_run=True)` (clone snapshot + บันทึกการ์ดจริง) จึง **ไม่ export เช่นกัน**
(ไฟล์เดิมของรอบนั้นยังอยู่ ไม่ถูกเขียนทับ). `run/_manual_resend.py --no-send` ก็ไม่ export. ถ้า `send_card` ไม่มีผู้รับคนใดส่งสำเร็จ ไฟล์ที่ export ไปแล้วยังค้างอยู่

`export_cycle` ไม่เช็กว่ามี snapshot: ถ้าเรียกเดี่ยวโดยที่ cycle นั้นยังไม่มี snapshot จะได้ไฟล์ที่มีแต่หัวตารางและอัปขึ้นไป

## auth มี 3 แบบ (โค้ดเลือกให้อัตโนมัติ)

| ตั้งค่าใน `.env` | backend | ต้องมีคน login? | ใช้กับ scheduler ได้? |
|---|---|---|---|
| `SP_CLIENT_ID` + `SP_CLIENT_SECRET` | Microsoft Graph (app-only) | ไม่ | **ได้ (แนะนำ)** |
| `SP_CLIENT_ID` + `SP_CERT_PATH` + `SP_CERT_THUMBPRINT` | SharePoint REST (app-only, certificate) | ไม่ | ได้ |
| ไม่ตั้งอะไร | SharePoint REST (device-flow) | **ใช่** | ไม่ได้ |

> **ทำไมแนะนำ Graph + secret:** ตั้งง่ายที่สุด (client secret สร้างใน Entra ได้ทันที
> ไม่ต้องทำ certificate) และ Microsoft Graph ยอมรับ app-only token ที่ออกด้วย secret
> ส่วน SharePoint REST **ไม่รับ** token ที่ออกด้วย secret จึงต้องใช้ certificate ถ้าจะไปทาง REST

---

## วิธี A (แนะนำ): Graph + client secret — **ต้องมี app registration**

ผู้ดูแล Entra ID ต้องมีสิทธิ์ Application Administrator และผูกสิทธิ์ SharePoint site ได้

1. **สร้าง app registration**
   Entra admin center → App registrations → New registration
   - Name: เช่น `approval-poc-sharepoint-export`
   - Supported account types: Single tenant
   - จด **Application (client) ID** → `SP_CLIENT_ID` และ **Directory (tenant) ID** → `SP_TENANT`

2. **สร้าง client secret**
   App registration → Certificates & secrets → Client secrets → New client secret
   → คัดลอก **Value** (เห็นครั้งเดียว) → `SP_CLIENT_SECRET`
   > secret มีวันหมดอายุ (เลือกได้สูงสุด 24 เดือน) ต้องสร้างใหม่ + อัปเดต `.env` ก่อนหมด

3. **ให้สิทธิ์ API** (App registration → API permissions → Add a permission →
   **Microsoft Graph** → Application permissions): เลือกอย่างใดอย่างหนึ่ง
   - `Sites.Selected` (แนะนำ — ปลอดภัยสุด เข้าได้เฉพาะ site ที่อนุญาต) หรือ
   - `Sites.ReadWrite.All` (เข้าได้ทุก site — เปิดกว้างกว่า)

   แล้วกด **Grant admin consent**

4. **ถ้าใช้ `Sites.Selected` ต้องผูก app เข้ากับ site ที่ใช้** (ไม่งั้น 403)
   ให้ admin รัน (PnP PowerShell):
   ```powershell
   Connect-PnPOnline -Url https://<tenant>-admin.sharepoint.com -Interactive
   Grant-PnPAzureADAppSitePermission -AppId <SP_CLIENT_ID> `
     -DisplayName "approval-poc-sharepoint-export" `
     -Site https://<tenant>.sharepoint.com/sites/<site> -Permissions Write
   ```
   ต้องเป็น `Write` เพราะต้องสร้างโฟลเดอร์ + อัปไฟล์

5. **ใส่ใน `.env`**
   ```
   SP_CLIENT_ID=<application client id>
   SP_CLIENT_SECRET=<secret value จากข้อ 2>
   ```
   เมื่อครบทั้งสองค่า โค้ดจะใช้ Graph app-only อัตโนมัติ (ไม่ถาม login)

---

## วิธี B: SharePoint REST + certificate — **ต้องมี app registration**

ใช้เมื่อนโยบายองค์กรบังคับ certificate หรือจะเลี่ยง Graph

1-2. สร้าง app registration เหมือนวิธี A ข้อ 1 (จด client id / tenant id)

3. **สร้าง certificate** (self-signed ใช้ได้สำหรับ POC)
   ```bash
   openssl req -x509 -newkey rsa:2048 -nodes -days 730 \
     -keyout sp_export_key.pem -out sp_export_cert.pem -subj "/CN=approval-poc-sharepoint-export"
   openssl x509 -in sp_export_cert.pem -noout -fingerprint -sha1 | sed 's/.*=//; s/://g'
   ```
   เก็บ `sp_export_key.pem` ไว้นอก repo (private key — ห้าม commit)

4. **อัป certificate ให้ app**: Certificates & secrets → Certificates → Upload certificate
   → เลือก `sp_export_cert.pem` (public cert)

5. **ให้สิทธิ์ API**: API permissions → Add a permission → **SharePoint** →
   Application permissions → **`Sites.Selected`** → Grant admin consent
   (ต้องเป็น SharePoint API เพราะ backend นี้เรียก SharePoint REST ไม่ใช่ Graph)

6. **ผูก app เข้า site** เหมือนวิธี A ข้อ 4 (`-Permissions Write`)

7. **ใส่ใน `.env`**
   ```
   SP_CLIENT_ID=<application client id>
   SP_CERT_PATH=/absolute/path/to/sp_export_key.pem
   SP_CERT_THUMBPRINT=<thumbprint จากข้อ 3>
   ```

---

## สิทธิ์ของผู้อนุมัติ (สำคัญ)

ผู้กดปุ่ม View ต้องมีสิทธิ์อ่าน site/โฟลเดอร์ `SP_ROOT_FOLDER` ด้วย ไม่งั้นจะเจอหน้า Access denied
ให้เพิ่มกลุ่มผู้อนุมัติเป็น Visitor ของ site (หรือแชร์โฟลเดอร์ให้กลุ่มนั้น) — การตั้ง app ข้างบนไม่ได้ให้สิทธิ์ผู้อนุมัติ

## ค่าใน `.env`

| ตัวแปร | จำเป็น | ความหมาย |
|---|---|---|
| `SP_TENANT` | ใช่ | เช่น `contoso.onmicrosoft.com` |
| `SP_SITE_URL` | ใช่ | URL ของ site |
| `SP_DOC_LIBRARY` | ไม่ (default `Shared Documents`) | document library |
| `SP_ROOT_FOLDER` | ไม่ (default `Approval_Exports`) | โฟลเดอร์ราก |
| `SP_CLIENT_ID` + `SP_CLIENT_SECRET` | วิธี A | Graph app-only |
| `SP_CLIENT_ID` + `SP_CERT_PATH` + `SP_CERT_THUMBPRINT` | วิธี B | REST app-only (certificate) |
| `SP_EXPORT_ENABLED` | ไม่ (default `1`) | `0` = ปิด export ทั้งระบบ |
| `EXPORT_HIDE_COLUMNS` | ไม่ | ดูหัวข้อ "คอลัมน์ที่ไม่ส่งออก" (ไม่ตั้ง = ใช้รายการเริ่มต้น; `-` = ไม่ซ่อน) |

Graph app ตัวเดียวกันนี้ใช้อ่าน/เขียน SharePoint List `Approver Config` ของ sync ด้วย (สิทธิ์เพิ่มเติม ดู `docs/sharepoint_config_list_setup.md`)

## ตรวจสิทธิ์เขียนของ Service Principal

`sandbox/test_write.py` รันทดสอบ read/write บน site จริงด้วย Graph (client secret) — สร้างโฟลเดอร์/ไฟล์ทดสอบใน document library และ list ชั่วคราว แล้วลบทิ้ง
พร้อมพิมพ์ roles ใน access token — ใช้ยืนยันว่า app มีสิทธิ์พอก่อนใช้งานจริง (เขียนลง site จริง จึงรันเมื่อไม่มีใครใช้ library นั้น)

```bash
python sandbox/test_write.py          # ลบข้อมูลทดสอบหลังรัน
python sandbox/test_write.py --keep   # เก็บข้อมูลทดสอบไว้
```

## ทดสอบ export จริง

```bash
# 1) export อย่างเดียว (ดูว่าอัปได้ + ได้ URL + backend ที่ใช้) — ต้องมี snapshot ของ cycle นั้นอยู่แล้ว
#    (ตัวอย่างนี้ใช้ snapshot ที่มีอยู่ของ NON_SAP_UPPC/6590 รอบ 2026-11)
python src/sharepoint_export.py --source-key NON_SAP_UPPC --routing-value 6590 --cycle 2026-11

# 2) ส่งการ์ดจริง (ถึง owner/admin ตัวจริงของบริษัทนั้น; ต้องมี rule active และยังไม่มีการ์ดของรอบนั้น)
#    แล้วเปิดปุ่ม View เช็กว่าได้ไฟล์ชุดเดียวกับยอดบนการ์ด
python src/send_card.py --source-key NON_SAP_UPPC --routing-value 6590 --cycle <รอบที่ยังไม่มีการ์ดของบริษัทนี้>

# 3) เช็กกรณีล้ม: ใส่ SP_SITE_URL ผิดชั่วคราว → ต้องเห็น [WARN] และการ์ดไปโดยไม่มีปุ่ม View
```

## คอลัมน์ที่ไม่ส่งออกในไฟล์ปุ่ม View (source แบบ WIDE)

ไฟล์ Excel ของ source แบบ WIDE (ตารางที่ mirror จาก `hr` ทุกคอลัมน์) ส่งออก `company_code` และคอลัมน์ข้อมูลทั้งหมด
**ยกเว้น** คอลัมน์ที่ซ่อนเป็นค่าเริ่มต้น: เลขบัตรประชาชน, เลขภาษี (รวมของคู่สมรส), เลขประกันสังคม, passport (เลข/วันหมดอายุ),
บัญชีธนาคาร (ชื่อธนาคาร/สาขา/เลขบัญชี) และตัวเลขเงินเดือน/การปรับเงินเดือน
(รายชื่อเต็ม 17 คอลัมน์อยู่ที่ `_DEFAULT_HIDDEN` ใน `src/sharepoint_export.py`; เทียบชื่อแบบไม่สนตัวพิมพ์; ชื่อที่ไม่มีในตารางของระบบนั้นถูกมองข้าม)

คอลัมน์ที่ซ่อนยังถูกเก็บและ merge ตามปกติ ซ่อนเฉพาะไฟล์ที่ขึ้น SharePoint

ปรับรายการได้ที่ `.env`:

```
EXPORT_HIDE_COLUMNS=identification_card_id,tax_id,salary   # แทนที่รายการเริ่มต้นทั้งหมด (ไม่สนตัวพิมพ์)
EXPORT_HIDE_COLUMNS=-                                       # ไม่ซ่อนอะไรเลย
```

ยังไม่ซ่อนโดยค่าเริ่มต้น: ที่อยู่/เบอร์โทร, ข้อมูลครอบครัว, ศาสนา, วันเกิด, ผลประเมิน/talent review
ถ้าต้องการซ่อนกลุ่มเหล่านี้ ให้เพิ่มชื่อคอลัมน์ใน `EXPORT_HIDE_COLUMNS`

ค่าข้อความที่ขึ้นต้นด้วย `=` ถูกบังคับเป็นข้อความธรรมดา ไม่ให้ Excel ตีความเป็นสูตร

ทดสอบ (ในหน่วยความจำ ไม่อัปโหลด ไม่เขียน DB): `py sandbox/_verify_excel_export.py` — 19 checks; อ่าน snapshot ของ `NON_SAP_UPPC` / `6590` / รอบ `2026-11`
(ต้องมีอยู่แล้วและมี 111 แถว — โค้ดทดสอบ hard-code ตัวเลขนี้) กับรายชื่อคอลัมน์ของตาราง snapshot ทั้งสองระบบ

source แบบ CANONICAL (legacy, ใช้โดยเทสต์เดิมเท่านั้น) export 6 คอลัมน์ `business_key, record_name, record_status, effective_date, attributes_json, source_as_of` จาก `approval.approval_snapshot`
และไม่ใช้ `EXPORT_HIDE_COLUMNS`
