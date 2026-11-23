# ภาพรวมระบบ Team Approval — ลอจิกปัจจุบัน

เอกสารหลักสำหรับอ่านก่อนเขียน test case: ระบบทำอะไร ทำงานตามลำดับไหน ผลลัพธ์/รหัสผลมีอะไรบ้าง
เขียนจากโค้ดจริง (`src/*.py`, `sql/*.sql`) รายละเอียดเชิงลึกแยกไฟล์ (ดูหัวข้อ 11)

---

## 1. ระบบนี้ทำอะไร

ระบบรับข้อมูลพนักงานที่ทีม HR data โหลดไว้ใน `datatank_thai.hr` ให้ **เจ้าของข้อมูลของแต่ละบริษัทอนุมัติ** ผ่านการ์ด
ก่อนจะเข้าตารางปลายทาง และถ่ายภาพปลายทางเป็นรายเดือน หลักการ:

- **อนุมัติก่อน แล้วค่อยเข้าปลายทาง** ไม่มีข้อมูลเข้าตารางปลายทางโดยไม่ผ่านการอนุมัติ
- **ผู้อนุมัติเห็นชุดไหน merge ชุดนั้น** ตอนส่งการ์ดระบบถ่ายภาพ (snapshot) ของ `hr` เก็บไว้ merge อ่านจากภาพนั้น
  ไม่อ่าน `hr` สด ข้อมูลใน `hr` ที่เปลี่ยนหลังส่งการ์ดไม่เข้ารอบที่อนุมัติไปแล้ว
- **รันซ้ำได้ปลอดภัย** ทุกขั้นมีตัวกันซ้ำ (unique index, cycle guard, idempotency ของ callback, ข้ามการ์ดที่ส่งแล้ว)
- **ใครต้องอนุมัติ ตั้งใน SharePoint List ที่เดียว** ไม่ต้องแก้โค้ดหรือ DB

### องค์ประกอบ

| ส่วน | หน้าที่ |
|---|---|
| SharePoint List `Approver Config` | 1 แถว = 1 บริษัท: owner (ผู้อนุมัติ), admin (กดแทน), Active |
| Azure SQL `datatank_thai` | `hr` (ข้อมูลจาก HR data team), `approval` (state/config/snapshot), `ops` (freshness), `dbo` (ตารางปลายทาง) |
| Power Automate (PA) | รับ payload จาก `send_card` แล้วส่งการ์ดถึงผู้รับ; ยิงผลที่กดกลับมาที่ callback |
| FastAPI callback (`src/callback_app.py`) | รับผล APPROVE/REJECT (Bearer token) |
| Microsoft Graph (app-only) | อ่าน/เขียนสถานะ SharePoint List และอัปโหลดไฟล์ Excel ให้ปุ่ม "View records" |
| Windows Task Scheduler (`scheduler/`) | รันงานอัตโนมัติ 5 งาน (หัวข้อ 3) |

---

## 2. ข้อมูลและตาราง (โครงสร้าง WIDE)

```
hr.non_sap_<ชื่อ> / hr.sap_<รหัสบริษัท>     ← HR data team โหลด (ทุกรอบเก็บ _load_at)
        │  view "load ล่าสุด": hr.v_non_sap_<ชื่อ> / hr.v_sap_<รหัส>   (แถวที่ _load_at = MAX)
        ▼  1 view = 1 source (source_key)
approval.approval_snapshot_header + approval_snapshot_non_sap | _sap      ← ภาพตอนส่งการ์ด (cv = card_version)
        ▼  merge (หลัง APPROVED)
dbo.non_sap_target | dbo.sap_target                                       ← ปลายทาง SCD type 2
        ▼  ถ่ายภาพรายเดือน
dbo.NON_SAP_<yyyyMM> | dbo.SAP_<yyyyMM>
```

| เรื่อง | ค่า |
|---|---|
| source_key | non-SAP: `NON_SAP_<ชื่อ>` (key `scg_employee_id`) · SAP: `SAP_<รหัสบริษัท>` (key `personnel_number`) 1 บริษัท = 1 source |
| ตารางใน `hr` | non-SAP 72 คอลัมน์ → เก็บ 69 คอลัมน์ข้อมูล · SAP 315 คอลัมน์ → เก็บ 312 (ตัด `company_code`, `_log_id`, `_load_at`) |
| คอลัมน์ของ snapshot/target | ชื่อและชนิดเหมือน `hr` (`NVARCHAR(4000)`, `DATE`) + คอลัมน์ควบคุม (key, `row_hash`, `valid_from/to`, `is_active`, `row_state`, `cycle_id`, ...) |
| `row_hash` | SHA2_256 ของคอลัมน์ข้อมูลทั้งหมด (แบ่งก้อนละ 100 คอลัมน์ เพราะ `CONCAT` รับได้ไม่เกิน 254 อาร์กิวเมนต์) |
| SCD2 | 1 (`source_key`, `company_code`, `business_key`) มีแถว `is_active=1` ได้แถวเดียว (unique index แบบกรอง) `row_state` = `ACTIVE` / `DELETED` |
| ชื่อตาราง | กำหนดที่เดียวที่ `src/wide_layout.py` (`TABLES`) |
| snapshot รายเดือน | สำเนา **ทุกแถว `is_active=1` ของตารางปลายทางทั้งตาราง** (ทุกบริษัท รวมแถว `DELETED`) |
| legacy | แบบ 7 คอลัมน์ + `attributes_json` (`*_old7`, `approval.approval_snapshot`, `scan_load.py`, `snapshot.py`, `hr_position_target`) เหลือเฉพาะให้เทสต์เดิมรัน ไม่มี source จริงใช้; `HR_POSITION` เลิกใช้แล้ว |

รายละเอียดทุกตาราง/คอลัมน์: `docs/schema_reference.md` · เหตุผลของ WIDE: `docs/wide_layout.md`

---

## 3. ปฏิทินของ 1 รอบ (cycle `YYYY-MM`)

**cycle = เดือนที่ส่งการ์ด (วันที่ 25)** การ์ดต้องถูกตัดสินภายในเดือนนั้น แล้ว merge วันที่ 1 ของเดือนถัดไปด้วย cycle เดิม
(เช่น ส่ง 25 พ.ย. = cycle `2026-11` → merge 1 ธ.ค. `--cycle 2026-11` → ตาราง `NON_SAP_202611` / `SAP_202611`)

| เมื่อไร | งาน (Task) | คำสั่ง | ทำอะไร |
|---|---|---|---|
| ทุกวัน 04:00 | `ApprovalRetentionDaily` | `src/retention_purge.py` | ลบแถว log/snapshot เก่า (หัวข้อ 9) |
| ทุกวัน 05:30 | `ApprovalSyncConfigDaily` | `src/sync_routing_from_sharepoint.py` | List → `routing_rule` (หัวข้อ 4) |
| ทุกวัน 06:00 | `ApprovalExpireResendDaily` | `src/expire_and_resend.py` | การ์ดหมดอายุ → ส่งใบใหม่ (หัวข้อ 6) |
| วันที่ 25 06:30 | `ApprovalSendMonthly` | `src/send_monthly.py` | ส่งการ์ดใบแรกของรอบให้ทุกบริษัทที่ active (หัวข้อ 5) |
| วันที่ 1 03:00 | `ApprovalUnifiedMonthly` | `src/scan_unified.py` | merge + ปิดบริษัท + snapshot รายเดือน (หัวข้อ 8) |

> wrapper `scheduler/run_monthly_unified.ps1` ใช้ **เดือนก่อนหน้า** เป็น cycle เมื่อไม่ส่ง `-Cycle` (ดู `scheduler/README.md`)
> task ที่เลิกใช้และ `register_tasks.ps1` ถอนออกให้: `ApprovalEscalateAdminDaily` (escalate, หัวข้อ 7) และ `ApprovalScanLoadMonthly` (legacy)

---

## 4. SharePoint List → `routing_rule` (sync)

### 4.1 List `Approver Config` (1 แถว = 1 บริษัท)

| คอลัมน์ | ใครกรอก | หมายเหตุ |
|---|---|---|
| `Company` | user | รหัสบริษัท |
| `CompanyName`, `ShortName` | user | ชื่อบริษัท (ต้องมี `CompanyName`) |
| `System` | user | `SAP` / `NON_SAP` (เปลี่ยนไม่ได้หลังตั้งแล้ว) |
| `DataOwnerEmail` | user | owner ผู้รับการ์ดและกดอนุมัติ (1 คน) |
| `AdminEmail` | user | admin กดแทน owner ได้ (ไม่บังคับ; ต้องเป็นคนละคนกับ owner) |
| `Active` | user | ปิดการส่งการ์ดโดยไม่ลบแถว |
| `SyncStatus`, `SyncMessage` | **ระบบเขียน** | `OK`/`ERROR` + เหตุผล เช่น `synced; Source=SAP_0250` |

**ไม่มีช่อง Source** ระบบหา source เองจาก Company + System (`src/source_discovery.py`): อ่านค่า `company_code` ที่มีจริงใน view
`hr.v_sap_<ตัวเลข>` / `hr.v_non_sap_<ชื่อ>` แล้วลงทะเบียน source ใน `source_registry` ให้ถ้ายังไม่มี หลังตรวจว่าคอลัมน์ของ view ตรงกับตาราง snapshot/target
(`src/source_registration.py`) object อื่นใน `hr` (demo, test, `sap_no_company`) ไม่ถูกเลือกเด็ดขาด

### 4.2 กติกาของ sync

| ผล | เงื่อนไข |
|---|---|
| แถวผ่าน → upsert `routing_rule` + เขียน `routing_rule_history` + `SyncStatus=OK` | ผ่านทุกข้อด้านล่าง |
| ปฏิเสธ (`SyncStatus=ERROR`, **ไม่แตะ `routing_rule`**) | ไม่มี Company/CompanyName/System/Owner; System ไม่ใช่ SAP/NON_SAP; อีเมลผิดรูปแบบหรือโดเมนไม่อยู่ใน `SYNC_ALLOWED_DOMAINS` (ถ้าตั้ง); owner = admin; Company ซ้ำใน List; **ไม่พบข้อมูลบริษัทใน `hr` ตาม System** (พิมพ์ผิด/เลือก System ผิด/ข้อมูลยังไม่เข้า); บริษัทพบในหลาย source; คอลัมน์ view ไม่ตรงตาราง; source ถูกปิดใน registry; System ต่างจากที่มีใน DB |
| เตือน `[WARN]` | owner/admin เปลี่ยนขณะมีการ์ด PENDING (ผู้รับใหม่ไม่ได้การ์ดใบเดิม) |
| ไม่ลบ/ไม่ปิด rule เอง | แถวที่หายไปจาก List ไม่ถูกแตะ (ปิดด้วย `Active=No` หรือ `--deactivate-missing`) |

---

## 5. วันที่ 25: ส่งการ์ด (`send_monthly` → `send_card`)

`send_monthly --cycle YYYY-MM` เลือก `routing_rule.active=1` ที่ `source_registry.active=1` แล้ว **ข้าม** บริษัทที่ปิดแล้ว
(`closed_from_cycle <= cycle`) หรือมีการ์ดของ cycle นั้นแล้ว (ทุกสถานะ) ส่งทีละบริษัท บริษัทหนึ่งล้มไม่หยุดตัวอื่น (exit 1 ถ้ามีล้ม)

ต่อบริษัท (`send_card`) ตามลำดับ:

1. อ่าน config ของ (source, company) จาก `routing_rule` / `source_registry`
2. **clone snapshot** จาก `hr.v_*` ลง `approval_snapshot_<system>` + header (`row_count`, `card_version`); ตรวจว่าคอลัมน์ของ view ตรงกับตาราง
3. **export Excel** จาก snapshot ขึ้น SharePoint: `{SP_DOC_LIBRARY}/{SP_ROOT_FOLDER}/{cycle}/{source_key}_{company}_{cycle}.xlsx`
   ซ่อนคอลัมน์ละเอียดอ่อนเป็นค่าเริ่มต้น (บัตรประชาชน ภาษี ประกันสังคม พาสปอร์ต ธนาคาร เงินเดือน/ค่าตอบแทน) ปรับด้วย `EXPORT_HIDE_COLUMNS`
   ล้มได้ = ส่งการ์ดโดยไม่มีปุ่ม View
4. ปั้น Adaptive Card; ยิง Power Automate **ถึง owner และ admin พร้อมกัน** (แต่ละคนมี `event_id` ของตัวเอง ใครกดก่อนชนะ)
5. **บันทึก `approval_status` = `PENDING`** (หลังยิง PA สำเร็จ) `card_version=1`, `expires_at = ตอนนี้ + 24 ชม.` **แต่ไม่เกิน 00:00 วันที่ 1 ของเดือนถัดจาก cycle**, `action=SENT`

> **เส้นตัดของรอบ:** `expires_at` ถูกจำกัดไม่เกิน 00:00 วันที่ 1 ของเดือนถัดไป (ตรงกับที่ `scan_unified` รัน 03:00) ผู้อนุมัติจึงกดได้ถึงสิ้นเดือนเท่านั้น
> กดหลังนั้นได้ `EXPIRED` ไม่ใช่ APPROVED ที่ไม่ถูกโหลด. ถ้าส่ง (เช่น `resubmit_card`) **หลัง**เส้นตัดจะไม่ถูกจำกัด และ `send_card` พิมพ์ `[WARN]` เมื่อการ์ดเหลืออายุน้อยกว่า 2 ชม. เพราะชนเส้นตัด
> การ์ดที่ค้าง PENDING ตอน deploy ต้องรัน `sql/migrate_clamp_pending_expiry.sql` หนึ่งครั้ง (หรือ deploy ก่อนวันที่ 25), `event_id` = ของผู้รับคนแรกที่ PA รับจริง, `sent_to` = บทบาทที่ PA รับจริง (`OWNER,ADMIN` / `OWNER` / `ADMIN`; NULL = ไม่ได้ส่ง เช่น `--no-send`) ถ้าถึงเฉพาะ admin แถวยังเป็น `PENDING` (`sent_to='ADMIN'`) และ `send_card` พิมพ์ `[WARN] การ์ดถึงเฉพาะ ADMIN ไม่ถึง OWNER`; ถ้าไม่มีใครได้รับจะไม่บันทึก PENDING. ทุก resend/resubmit ตั้ง `sent_to` ใหม่

| โหมด | ผล |
|---|---|
| `send_monthly --dry-run` | พิมพ์แผนเท่านั้น ไม่เขียนอะไร |
| `send_card` กับบริษัทที่มีการ์ดของรอบนั้นแล้ว | **ปฏิเสธ** ก่อน clone/export/ยิง PA พร้อมบอกคำสั่งที่ควรใช้ (ไม่เขียนทับ แม้การ์ดจะ APPROVED แล้ว) |
| `send_card --dry-run` (`DRY_RUN=1`) | พิมพ์แผน JSON (`PLANNED`/`WOULD_FAIL`, ผู้รับ, `rows_in_hr_now`, `columns_match`, ชื่อไฟล์ export, `existing_card`, `problems`) ไม่เขียนอะไร ไม่ยิง PA ไม่ export; exit 0/1 |
| `send_card --no-send` | ทดสอบ: clone snapshot + บันทึก PENDING จริง แต่ไม่ยิง PA/export (มีคำเตือน) ทำให้ `send_monthly` ข้ามบริษัทนั้นของรอบนี้ ใช้คู่กับ `--dry-run` ไม่ได้ ล้างด้วย `scripts/_undo_dry_run_card.py` |

---

## 6. Callback: ผู้อนุมัติกดการ์ด

`POST /approval/callback` (Bearer `CALLBACK_TOKEN`; token ว่าง = ปฏิเสธ 503 เว้นแต่ `CALLBACK_ALLOW_NO_AUTH=1` สำหรับ dev)

ลำดับ: ตรวจ token → ตรวจ payload → หาการ์ดจาก `approval_status` → หา rule → ตรวจสิทธิ์ → `claim` audit → ประทับสถานะ → ปิด audit

| ผลที่ตอบ | เมื่อ | บันทึก `approval_log` |
|---|---|---|
| HTTP 401 | ไม่มี/ผิด Bearer | — |
| HTTP 503 | token ฝั่ง server ว่าง (ไม่ได้เปิด no-auth) | — |
| HTTP 400 | payload ผิด (decision ไม่ใช่ APPROVE/REJECT, id ผิดรูปแบบ, `responder_email` ไม่ใช่อีเมล, ฟิลด์ยาวเกิน/มีอักขระควบคุม) หรือ `event_id` ซ้ำแต่ข้อมูลต่าง | — |
| `UNAUTHORIZED_RESPONDER` + reason | `UNKNOWN_REQUEST` (ไม่มีการ์ด), `NO_ROUTING_CONFIG`, `NOT_OWNER_OR_ADMIN` | ไม่เขียน (ปฏิเสธก่อน claim) |
| `DUPLICATE_IGNORED` | `event_id` นี้เคยถูกประมวลแล้ว (หรือกำลังประมวลไม่เกิน 300 วินาที) | ไม่เพิ่มแถว |
| `REJECTED_STAMP` + reason | `NOT_PENDING` (ตัดสินไปแล้ว/หมดอายุแล้ว; ยกเว้นกรณี `already recorded` ด้านล่าง), `STALE_CARD` (card_version ไม่ใช่ใบล่าสุด), `EXPIRED` (เลย `expires_at`) | `processing_status = IGNORED`, เหตุผลที่ `error_type` |
| `COMPLETED` | กดใบล่าสุดที่ PENDING และยังไม่หมดอายุ | `processing_status = COMPLETED` |
| `COMPLETED` + `"note": "already recorded"` | `mark_decision` ได้ `NOT_PENDING` แต่แถวการ์ดเก็บคำตัดสินนี้ไว้แล้ว (`APPROVED` สำหรับ APPROVE / `REJECTED` สำหรับ REJECT) บน `card_version` เดียวกัน, `responded_by` เดียวกัน (ไม่สนตัวพิมพ์), `responder_role` เดียวกัน: รอบก่อน stamp ผ่านแต่ `complete()` ล้ม (HTTP 500) แล้ว PA retry | ปิดแถวเป็น `COMPLETED` |
| HTTP 500 `processing failed` | stamp/audit ล้ม | `FAILED` (เก็บเฉพาะชื่อ exception) retry ได้ |

- สิทธิ์: owner หรือ admin ของ rule เทียบด้วย **Entra object id**; เทียบด้วย UPN ได้เฉพาะเมื่อตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1` และ rule ไม่มี object id (dev/POC)
- admin กด → `responder_role=ADMIN`, `acted_on_behalf_of` = UPN ของ owner; owner กด → `OWNER`
- ประทับสถานะ atomic: `UPDATE ... WHERE status='PENDING' AND card_version=... AND expires_at > เวลาที่กด`
- `PROCESSING` ที่ค้างเกิน 300 วินาที (process เดิมตาย) retry เข้ารับช่วงต่อได้

### state machine ของ `approval_status.status`

```
register_send ─► PENDING ─► APPROVED ─► (scan_unified: load_status = LOADED)
                    ├─► REJECTED   (ไม่โหลด; ส่งใหม่ด้วยมือเท่านั้น)
                    └─► EXPIRED ─► resend: PENDING (card_version+1)   [ก่อนวันที่ 1 ของเดือนถัดจาก cycle]
                                └► คงค้าง EXPIRED (lapse)             [ตั้งแต่วันที่ 1 ของเดือนถัดจาก cycle]
```
`load_status` (หลัง APPROVED): `LOADED` / `SUPERSEDED` (มีใบใหม่กว่าของบริษัทเดียวกัน) / `SKIPPED_EMPTY_SOURCE` / `SKIPPED_OLDER_CYCLE` (การ์ดรอบเก่าที่รอบใหม่กว่าโหลดไปแล้ว สถานะสุดท้าย ไม่หยิบซ้ำ) / `FAILED` (รันซ้ำจะหยิบใหม่)

---

## 7. งานรายวัน: expire / resend (และ escalate ที่เลิกใช้)

**`expire_and_resend`** (06:00): หยิบการ์ด `PENDING` ที่ `expires_at <= now + 60 นาที` (grace, `--grace-minutes`; กันการ์ดที่ `expires_at` เลย 06:00 ไปไม่กี่วินาทีถูกข้ามไปอีกวัน) →
`mark_expired` (atomic) → ถ้ายังไม่ถึงวันที่ 1 ของเดือนถัดจาก cycle: ส่งใหม่ผ่าน `send_card` เป็น `card_version+1`
(clone snapshot ใหม่ ณ ตอนนั้น, `resend_count+1`, `action=RESEND`, ใบเก่าใช้ไม่ได้ → `STALE_CARD`) · ถ้าถึงแล้ว: `LAPSED` คง `EXPIRED` ไม่ส่งใหม่
ใบที่ resend ล้มบันทึกเป็น error แล้วไปใบถัดไป การ์ดใบนั้นค้างเป็น `EXPIRED` และงานวันถัดไปไม่หยิบซ้ำ (ไม่ retry อัตโนมัติ)
แต่ละ error มี `card_left: EXPIRED` และ `fix` = คำสั่ง `resubmit_card` ที่พร้อมรัน (หัวข้อ 7.1) แก้สาเหตุก่อนแล้วรันคำสั่งนั้น
exit code: **0** ไม่มี error (ใบที่แพ้ race กับ callback ไม่นับ) · **1** มี resend ล้มอย่างน้อย 1 ใบ (wrapper `run_daily_expire.ps1` พิมพ์คำเตือน)

**`escalate_to_admin` — เลิกใช้ (legacy, ไม่อยู่ใน scheduler)** การ์ดทุกใบ (ส่งครั้งแรกและส่งใหม่ทุกวัน) ส่งถึง owner และ admin พร้อมกันอยู่แล้ว
ส่วน escalate ส่งการ์ดใบใหม่ (`card_version+1`) ให้ admin คนเดียว ทำให้การ์ดของ owner เป็น `STALE_CARD` โดยไม่ได้ใบใหม่ จึงเลิกใช้
โค้ดยังอยู่สำหรับรันมือ (`src/escalate_to_admin.py`; ต้องใส่ `--i-know-this-is-legacy` ไม่งั้นพิมพ์ `REFUSED` แล้ว exit 2, `--dry-run` ใช้ได้โดยไม่ต้องใส่) และคอลัมน์ `approval_status.escalated_at` ยังอยู่แต่ไม่มีงานตั้งค่าแล้ว

| flag | `expire_and_resend` (และ `resubmit_card`, `escalate_to_admin`) |
|---|---|
| `--dry-run` | แผนล้วน (`[PLAN] ...`) ไม่เขียน DB ไม่ส่งอะไร |
| `--no-send` | ทำกับ DB จริง (EXPIRED + clone + บันทึกการ์ดใหม่) แต่ไม่ยิง PA — ใช้ทดสอบ |
| `--now <ISO>` | จำลองเวลา (ไม่มี offset = ICT) มีผลกับการเทียบ `expires_at` และเส้นตัดรายเดือนเท่านั้น |

### 7.1 ส่งการ์ดใหม่หลัง REJECT / EXPIRED (`resubmit_card`, ผู้ดูแลสั่งเอง)

ไม่มีการส่งใหม่อัตโนมัติ: REJECT แปลว่าข้อมูลใน `hr` ต้องถูกตรวจ/แก้ก่อน ลำดับ: owner กด Reject → ทีม data แก้และโหลด `hr` ใหม่ →
ผู้ดูแลรัน `src/resubmit_card.py --source-key K --routing-value C --cycle YYYY-MM` → owner กด Approve → รัน `scan_unified --cycle` ของรอบเดิม
(ถ้าตารางรายเดือนของรอบนั้นมีแล้ว ใช้ `snapshot_unified.py --overwrite`)

| เรื่อง | พฤติกรรม |
|---|---|
| ส่งใหม่ได้เมื่อ | การ์ดของรอบเป็น `REJECTED` หรือ `EXPIRED` (รวมที่ค้างหลังเส้นตัดรายเดือน) และ rule ของบริษัทยัง active |
| ทำอะไร | ผ่าน `send_card` เป็น `card_version+1`: clone snapshot ใหม่จาก `hr` ณ ตอนนั้น, export Excel, ส่งถึง owner + admin, การ์ดกลับเป็น `PENDING` (`resend_count+1`, `action=RESEND`, ล้าง `responded_by`/`responder_role`/`load_status`) |
| กันชนกัน | เขียนทับเฉพาะถ้าการ์ดยังอยู่สถานะ/เวอร์ชันที่อ่านมา ไม่งั้น `RACE_LOST` ไม่เขียนอะไร |
| ผลลัพธ์ | `RESUBMITTED` · `PLANNED` (`--dry-run`) · `NOT_FOUND` (ไม่มีการ์ดของรอบนั้น) · `NOT_RESUBMITTABLE` (PENDING/APPROVED) · `RACE_LOST` — exit 0 เมื่อ `RESUBMITTED`/`PLANNED`, 1 อื่นๆ, 2 error |
| flag | `--dry-run` แผนล้วน · `--no-send` ทำกับ DB จริงแต่ไม่ยิง PA · `--expiry-hours` |

---

## 8. วันที่ 1: `scan_unified --cycle YYYY-MM`

1. **เลือกการ์ด**: `APPROVED` ของ cycle, `responded_at < cutoff` (default = ตอนนี้ เวลาไทย), `load_status` ไม่ใช่ `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE`
   ใบล่าสุดต่อ (source, company) ชนะ (เทียบ `responded_at` แล้ว `card_version`)
2. **`unified_load.merge_one`** ต่อใบ อ่านจาก snapshot ของ `card_version` ที่ถูก APPROVE ตามลำดับ guard:

| ลำดับ | ตรวจ | ผลเมื่อไม่ผ่าน (`scan_load_log.result`) |
|---|---|---|
| 1 | cycle เป็น `YYYY-MM` | `SystemExit` |
| 2 | มี source ที่ active และ rule ที่ active; ตาราง snapshot/target คอลัมน์ตรงกัน | `NO_CONFIG` |
| 3 | ถือ applock ของ (source, company) | `FAILED_LOCK` |
| 4 | cycle guard: cycle < `last_cycle_id` ของคู่นี้ (ไม่ใช่รอบปิด) | `REJECTED_OLDER_CYCLE` (→ `load_status = SKIPPED_OLDER_CYCLE` สถานะสุดท้าย ไม่นับ fail) |
| 5 | มี snapshot header ของ cv นั้น / จำนวนแถวจริง = `header.row_count` | `FAILED_NO_SNAPSHOT` / `FAILED_SNAPSHOT_INCOMPLETE` |
| 6 | DQ: `business_key`/`company_code` NULL หรือ `business_key` ซ้ำ | `FAILED_DQ` |
| 7 | snapshot ว่าง (0 แถว) | `SKIPPED_EMPTY_SOURCE` (ไม่แตะ target) |
| 8 | delete threshold: จะปิดแถวมากกว่า `SCAN_DELETE_MIN` (10) **และ** มากกว่า `SCAN_DELETE_PCT` (20%) ของ ACTIVE (หรือ `source_registry.delete_threshold_pct`) | `FAILED_DELETE_THRESHOLD` |
| 9 | exception อื่น | `FAILED_EXCEPTION` (เก็บเฉพาะชื่อ exception + SQLSTATE) |
| ผ่านทั้งหมด | merge ใน transaction เดียว | `LOADED` |

   merge 3 ขั้น (scope ด้วย `source_key` + `company_code` เสมอ): ปิดเวอร์ชันที่ `row_hash` เปลี่ยน (หรือแถวที่เคย DELETED) → insert เวอร์ชันใหม่ของแถวใหม่/ที่เปลี่ยน →
   แถวที่หายจาก snapshot: ปิดของเดิมแล้วเพิ่มแถว `DELETED` (ไม่ลบจริง) · เขียน `ops.source_load_status` + `approval.scan_load_log` (insert/update/delete/nochange)
   ผล `LOADED`/`SKIPPED_EMPTY_SOURCE` → `load_status` ตามนั้น; `REJECTED_OLDER_CYCLE` → `SKIPPED_OLDER_CYCLE` (ไม่นับ fail); ผลอื่น (`NO_CONFIG`, `FAILED_*`) → `FAILED` (นับเป็น fail ของรอบ)
3. **ปิดบริษัท (closure)**: rule ที่ยัง active และ `closed_from_cycle <= cycle` และยังไม่ `CLOSED` → ทุกแถว ACTIVE เป็น `DELETED` ไม่อ่าน snapshot และข้าม delete threshold → `CLOSED`
   ปิดบริษัทจริง: ตั้ง `closed_from_cycle` (SQL มือ) **ขณะ rule ยัง active** → รันงานปิด → จึงตั้ง `Active=No` ใน List (`send_monthly` ข้ามบริษัทที่ปิดแล้ว)
4. **snapshot รายเดือน** (`snapshot_unified.snapshot_all`; เฉพาะเมื่อไม่มี merge/closure ล้ม): แต่ละระบบ NON_SAP / SAP

| กรณี | ผล |
|---|---|
| guard ต่อคู่ (source, company) ที่ active: ทุกคู่ต้องมีผลสำเร็จของ cycle นี้ (`LOADED`/`CLOSED`/`SKIPPED_EMPTY_SOURCE`/`REJECTED_OLDER_CYCLE`) | ไม่ครบ → `SNAPSHOT_BLOCKED` (A = ยังไม่มีผล เช่น ยังไม่กด/ถูก REJECT, B = โหลดไม่สำเร็จ, C = เคย LOADED แต่รอบนี้ว่าง) ข้ามได้ด้วย `--force` |
| ตารางของเดือนนั้นมีอยู่แล้ว | `SNAPSHOT_SKIPPED` ยกเว้น `--overwrite` (สลับแบบ atomic ผ่านตาราง `__tmp`) |
| ระบบมี rule WIDE + CANONICAL active ปนกัน | `SNAPSHOT_BLOCKED` (mixed layouts) |
| ระบบไม่มี rule active เลย | ยังถ่ายถ้าตารางปลายทางของระบบนั้นมีแถว `is_active=1` (เช่น ทุกบริษัทปิดหรือ Active = No แล้ว); `SNAPSHOT_NOT_APPLICABLE` เฉพาะ SAP ที่ไม่มีทั้ง rule active และแถว active (ไม่เคยมีข้อมูล SAP) |
| สำเร็จ | `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` = ทุก `is_active=1` ของตารางปลายทาง + PK (`source_key`, `company_code`, `business_key`) |

| exit code ของ `scan_unified` | ความหมาย |
|---|---|
| 0 | เรียบร้อย |
| 1 | มี merge/closure/snapshot ล้ม |
| 2 | merge สำเร็จ แต่ snapshot รายเดือนถูก BLOCKED |

บริษัทที่การ์ดถูก REJECT (หรือค้าง EXPIRED) ไม่ถูกโหลด และทำให้ snapshot ของระบบนั้น BLOCKED (กลุ่ม A ข้อความแสดงสถานะการ์ด เช่น `SAP_0750/0750(REJECTED)`)
แก้ด้วยการส่งใหม่ (หัวข้อ 7.1) แล้วรัน `scan_unified --cycle` ของรอบเดิมซ้ำ หรือยืนยันข้ามด้วย `--force` หรือปิด rule ของบริษัทนั้น

---

## 9. งานดูแล

| งาน | รายละเอียด |
|---|---|
| retention (`src/retention_purge.py`, 04:00) | ลบ `scan_load_log`, `approval_log` และ snapshot ของการ์ดที่จบแล้ว (REJECTED, EXPIRED, APPROVED+LOADED) ที่เก่ากว่า 365 วัน (`--days`, ขั้นต่ำ 30) ทีละ batch; มี `--dry-run` |
| freshness | `ops.source_load_status` (ผลโหลดล่าสุดต่อ source+company) และ view `ops.v_source_freshness` / `ops.v_source_sla_history` (flag `NEVER_LOADED`/`CLOSED`/`FAILING`/`STALE`/`OK`) ครอบคลุมทั้ง SAP และ NON_SAP (คอลัมน์ `source_system`) |
| ประวัติผู้อนุมัติ | `approval.routing_rule_history` (ค่าเดิม/ใหม่ + ใครแก้ใน List) |

---

## 10. หลักที่ยึดทั้งระบบ (ใช้เป็นฐาน test case)

- **Collation CS_AS** บนคอลัมน์ key: `AB01` ≠ `ab01`; มี CHECK กัน space ท้าย
- **ทุก query ใช้ parameter**; ชื่อตาราง/คอลัมน์ที่ต่อ string ผ่าน whitelist หรือ regex เท่านั้น (ชื่อคอลัมน์มาจาก `sys.columns` และตรวจ `[A-Za-z_][A-Za-z0-9_]*`)
- **atomic transition**: conditional `UPDATE` + ตรวจ rowcount แทน lock (callback ชน expire ชน resubmit)
- **idempotent**: `event_id` (PK ใน `approval_log`), unique index การ์ด 1 ใบต่อบริษัทต่อ cycle (`UX_status_one_card_per_company`), cycle guard, `send_monthly` ข้ามบริษัทที่ส่งแล้ว
- **ไม่เก็บค่าข้อมูลพนักงานใน log**: `error_message` / `error_type` เก็บเฉพาะชื่อ exception + SQLSTATE
- **เวลาทั้งระบบเป็นเวลาไทย (ICT)** เก็บเป็น naive datetime
- **ข้อมูลละเอียดอ่อน**: ไฟล์ Excel ซ่อนคอลัมน์ละเอียดอ่อนเป็นค่าเริ่มต้น แต่ตารางปลายทางเก็บครบ (ยังไม่ได้ตั้ง masking/สิทธิ์ระดับตาราง)

### ข้อจำกัดที่รู้ (ตรวจกับโค้ดแล้ว)

| เรื่อง | พฤติกรรมปัจจุบัน |
|---|---|
| `scan_unified --dry-run` | ไม่เขียน target/status แต่ guard ที่ล้มอาจเขียนแถว log และการ์ดซ้ำของบริษัทเดียวกันอาจถูกมาร์ค `SUPERSEDED` |
| แถวใน `approval_log` ก่อนเพิ่มสถานะ `IGNORED` | การกดที่ถูกละเลยยังเป็น `COMPLETED` (แยกย้อนหลังไม่ได้) |

---

## 11. เอกสารที่เกี่ยวข้อง

| เอกสาร | เนื้อหา |
|---|---|
| `README.md` | ติดตั้งและเริ่มใช้งาน · `HOW_TO_RUN.md` คู่มือรันทีละงาน |
| `docs/wide_layout.md` | โครงสร้าง WIDE, การเพิ่ม/ลดบริษัท, เมื่อ `hr` เปลี่ยนคอลัมน์ |
| `docs/schema_reference.md` | ทุกตาราง/คอลัมน์/constraint |
| `docs/design_unified_target.md`, `docs/design_approval_snapshot.md` | ดีไซน์ merge (SCD2) และ snapshot ตอนส่งการ์ด |
| `docs/unified_operations_guide.md` | คู่มือ merge/snapshot/log สำหรับผู้ดูแล + แก้ปัญหา |
| `docs/flow_reference.md`, `docs/log_flow.md`, `docs/log_logic_detail.md` | รายละเอียดแต่ละ flow และ log |
| `docs/sharepoint_config_list_setup.md`, `docs/sharepoint_export_setup.md`, `docs/callback_tunnel_setup.md` | ตั้งค่า List, Excel export, callback |
| `docs/design_retention.md`, `docs/design_scan_load.md` | retention และ scan/load แบบ legacy |
| `sandbox/TEST_LADDER.md` | ลำดับทดสอบ + สถานการณ์ end-to-end ตามปฏิทิน |
| `docs/test_results_events.md` | ผลทดสอบในอดีตและปัญหาที่เคยเจอ |
