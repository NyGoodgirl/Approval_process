# วิธีรันระบบ Approval — คู่มือใช้งาน

คู่มือรันแบบ step-by-step สำหรับ **เครื่องที่ setup เสร็จแล้ว** (schema + seed + .env ครบ)
ถ้ายังไม่ setup ดู `README.md` หัวข้อ "เริ่มต้น" ก่อน

> มีสคริปต์ช่วยรันอยู่ในโฟลเดอร์ `run/` — ใช้แทนการพิมพ์คำสั่งยาวได้ (ดูหัวข้อ "ทางลัด")

---

## 0. เปิด PowerShell เข้าโฟลเดอร์โปรเจกต์

```powershell
cd c:\2026\Kiro\project\team_approval_poc
```
คำสั่งทั้งหมดใช้ `py` (ตัว launcher ของ Windows) ไม่ต้อง activate venv ก็ได้

เช็กว่าต่อ Azure SQL ได้ก่อน:
```powershell
py scripts\connect_test.py
```
ควรเห็น `Connected OK` + ชื่อ database

---

## 1. ส่งการ์ดขออนุมัติ (Flow 1)

```powershell
# ลองก่อนแบบไม่ยิงจริง (ปั้นการ์ด + เขียน PENDING เท่านั้น)
py src\send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11 --dry-run

# ส่งจริง -> การ์ดเด้งเข้า Teams ของ approver
py src\send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11
```

ตัวเลือกเสริม:
- `--expiry-hours 0` ให้การ์ดหมดอายุทันที (ไว้ทดสอบ resend)
- export SharePoint + ปุ่ม View **เปิดอัตโนมัติ** (ยกเว้น `--dry-run`); export ล้ม = ส่งการ์ดโดยไม่มีปุ่ม View
  - `--no-export-view` ปิด / `--export-view` บังคับ (แม้ dry-run)
  - ถ้าตั้ง `SP_CLIENT_ID` + `SP_CLIENT_SECRET` (Graph app-only) จะไม่ต้อง login และใช้ใน scheduler ได้;
    ถ้าไม่ตั้ง จะถอยไปใช้ certificate (`SP_CERT_PATH` + `SP_CERT_THUMBPRINT`) แล้วค่อย device-flow (ต้อง login)
    ดู `docs/sharepoint_export_setup.md`
- ไม่มี `--request-id`: ระบบประกอบ `request_id` เองเป็น `<source_key>:<routing_value>`
  (เช่น `HR_POSITION:1000`) เพื่อบังคับ 1 company = 1 คำขอต่อรอบ
- การ์ดส่งแยกรายผู้รับ (owner และ admin ถ้ามี) คนละ `event_id` — ใครกดก่อนชนะ คนหลังได้ `REJECTED_STAMP`

---

## 2. รับผล Approve/Reject (Flow 2 — callback endpoint)

ต้องเปิด endpoint ค้างไว้ให้ Power Automate ยิงผลกลับ **(เปิดในหน้าต่าง PowerShell แยก — มันรันค้าง)**

```powershell
py -m uvicorn callback_app:app --app-dir src --host 0.0.0.0 --port 8080
```

- dev: ต้อง expose ออกเน็ตให้ Power Automate เข้าถึง (เช่น cloudflared / ngrok)
  แล้วเอา public URL ไปใส่ใน PA flow (action HTTP ที่ยิงกลับ)
- พอกด **Approve** บนการ์ด → status ใน DB เปลี่ยนเป็น `APPROVED`, audit = `COMPLETED`
- ปิด endpoint = กด `Ctrl + C` ในหน้าต่างนั้น

---

## 3. โหลดเข้า target — วันที่ 1 ของเดือน (scan/load)

```powershell
py src\scan_load.py --cycle 2027-01 --dry-run    # ดูแผน (ไม่เขียน target)
py src\scan_load.py --cycle 2027-01              # โหลดจริง
```

เอา APPROVED ที่ทันรอบมาลง `dbo.hr_position_target`:
- เพิ่มใหม่ / แก้ (ปิดเวอร์ชันเก่า + เพิ่มใหม่) / ลบ (บันทึกว่าถูกลบ ไม่ลบจริง)
- มี guard: source ว่าง, key ซ้ำ, ลบเกินเกณฑ์ (>20% และ >10 แถว)
- รันซ้ำ cycle เดิมปลอดภัย (idempotent — เช็กจาก load_status)

**log การ merge:** ทุกรอบ scan เขียน audit ลงตาราง `approval.scan_load_log`
(1 แถว/company) บันทึก insert/update/delete/nochange กี่แถว, result, เวลา, error
→ query ย้อนได้ว่าแต่ละเดือน merge อะไรไปบ้าง (ดูหัวข้อ 7 หรือ `.\run\scanlog.ps1`)

ตัวอย่าง output ที่ scan คืน (ต่อ company):
```json
{"result": "LOADED", "src": 7, "active_before": 4,
 "inserted": 2, "updated": 1, "deleted": 1, "nochange": 3}
```

**กรณีการลบ (track delete):** ถ้า record หายจาก source → target ไม่ลบแถวจริง
แต่เพิ่มแถว `row_state='DELETED'` + `deleted_at` → ยังเห็นได้ว่าเคยมีแล้วถูกลบเมื่อไหร่

---

## 3.5 snapshot รายเดือน — `NON_SAP_<yyyyMM>`

ถ่ายภาพ target หลัง merge เสร็จ → ตารางแยกต่อเดือน (freeze) เพื่อย้อนดูว่า
"ณ สิ้นเดือนนั้นข้อมูลเป็นยังไง" เช่น cycle 2026-10 → `dbo.NON_SAP_202610`

```powershell
py src\snapshot.py --cycle 2026-10              # สร้าง snapshot (skip ถ้ามีแล้ว)
py src\snapshot.py --cycle 2026-10 --overwrite  # ทับของเดิม (atomic swap)
py src\snapshot.py --cycle 2026-10 --force      # ข้าม guard ความครบ (ยืนยันโดยคน)
# หรือ: .\run\snapshot.ps1 -Cycle 2026-10
```

- เก็บเฉพาะแถว **active ปัจจุบัน** (`is_active=1`) = พนักงานที่อยู่ + ตัวที่ถูกมาร์ค DELETED เดือนนี้
- **guard ความครบ:** ก่อน snapshot เช็กว่าทุก company ใน `routing_rule` (active) โหลดสำเร็จครบใน cycle นั้น
  ถ้าไม่ครบ → **BLOCKED** (ไม่ทำ) พร้อมบอกว่าขาด company ไหน แยก 3 กลุ่ม:
  - A = ยังไม่มี APPROVED (ตามคนส่งไฟล์/อนุมัติ)
  - B = APPROVED แล้วแต่ยังไม่โหลด / NO_CONFIG,BAD_CONFIG (แก้ config)
  - C = เคย LOADED แต่รอบนี้ source ว่าง → ยืนยันบริษัทปิดด้วย `--force`
- **default = skip** ถ้าตาราง snapshot เดือนนั้นมีอยู่แล้ว (กันทับภาพสิ้นเดือนเงียบ ๆ)
- บันทึกผลลง `scan_load_log` (result = SNAPSHOT / SNAPSHOT_SKIPPED / SNAPSHOT_BLOCKED / SNAPSHOT_FAILED)

**exit code (ใช้แยกการแจ้งเตือน):**
| code | ความหมาย | ทำอะไรต่อ |
|---|---|---|
| 0 | สำเร็จ หรือ SKIPPED (มีอยู่แล้ว) | ไม่ต้องทำอะไร |
| 2 | BLOCKED — ข้อมูลไม่ครบ | ตามงานให้ครบ แล้วรัน `--force` เมื่อยืนยัน |
| 1 | FAILED — error ระบบ (เช่น PK ล้ม) | สืบปัญหา (เช่น target มี active ซ้ำ key) |

> scheduler (`run_monthly_scan.ps1`) จะเรียก snapshot ต่อหลัง scan สำเร็จ **โดยไม่ส่ง
> `--force`/`--overwrite`** (ต้องเป็นการตัดสินใจของคนเท่านั้น) ถ้า BLOCKED จะเตือนให้ตามงาน

---

## 3.9 Unified merge (โซน A) — รวมทุก source ลง `dbo.non_sap_target`

ระบบรวม 20+ source ไว้ **ตารางเดียว** `dbo.non_sap_target` โดยกันข้อมูลข้าม source ปนกัน
ด้วย `source_key` (scope ทุก operation). source ทุกตัวเป็นข้อมูลโครงเดียวกัน (canonical) อยู่ใน
**ODS** แล้ว — คนละตารางแต่หน้าตาเหมือนกัน. `approval.source_registry.src_view` ชี้ตาราง ODS
ตรง ๆ (`dbo.ods_<SOURCE_KEY>`) ไม่ต้องมี view แปลง

> ★ **merge อ่านจาก snapshot (ไม่ใช่ ODS สด):** ตอนส่งการ์ด `send_card` ถ่ายสำเนา ODS เข้า
> `approval.approval_snapshot` (ป้องกัน ODS ถูกแก้ระหว่างรออนุมัติ). วันที่ 1 `merge_one` อ่านจาก
> snapshot ของ card_version ที่อนุมัติ. ดูหลักการเต็มใน `docs/design_approval_snapshot.md` และ
> `docs/unified_operations_guide.md §0.5`.

```powershell
# === flow หลัก (วันที่ 1): scan APPROVED → merge ทุก source → closures → snapshot ===
py src\scan_unified.py --cycle 2027-01            # จริง
py src\scan_unified.py --cycle 2027-01 --dry-run  # ไม่เขียน/ไม่ mark/ไม่ snapshot

# === เรียก engine ตรง (debug / รันเฉพาะส่วน) ===
# merge 1 (source, company)
py src\unified_load.py --source-key SOURCE_B --company 1000 --cycle 2027-01
# merge ทุก (source, company) ที่ active (ไม่ผ่าน approve — สำหรับ source push ไฟล์)
py src\unified_load.py --cycle 2027-01 --all
# batch ปิดบริษัท (closed_from_cycle <= cycle และยังไม่ CLOSED)
py src\unified_load.py --cycle 2027-01 --closures
```

> flow ที่ต้องการ (หลัง user กด Approve): **วันที่ 1 → `scan_unified.py` scan หา APPROVED แล้ว
> merge ทุก source ที่ approve เข้า `non_sap_target` (ตารางเดียว) → snapshot `NON_SAP_<yyyyMM>`**.
> เพิ่ม source จริง = ตาราง/view ใน `datatank_thai.hr` ที่โครงตรงกับตารางปลายทาง + ลงทะเบียนด้วย
> `scripts/register_wide_source.py` + เพิ่มแถวผู้อนุมัติใน SharePoint List (ไม่แตะโค้ด ไม่ต้องสร้าง view)
> ดูขั้นตอนใน `docs/wide_layout.md` หัวข้อ 5 (`sql/ods_source_template.sql` เป็นวิธีเดิมแบบ 7 คอลัมน์)

พฤติกรรมสำคัญ:
- **กันปน:** ทุก op (insert/update/delete) filter `source_key + company_code` เสมอ —
  merge SOURCE_B ไม่แตะแถวของ SOURCE_C แม้ company เดียวกัน
- **contract check:** เช็ก view ว่ามีคอลัมน์ canonical ครบ + type ตรง ก่อน merge
  (ปัจจุบันจับตอน clone ส่งการ์ด: ขาด/ไม่มีตาราง → ไม่มี snapshot → merge ได้ `FAILED_NO_SNAPSHOT`)
- **cycle guard:** approve รอบเก่าหลังโหลดรอบใหม่ไปแล้ว → `REJECTED_OLDER_CYCLE` (ไม่ทับของใหม่)
- **track delete:** record หายจาก source → ไม่ลบจริง แต่มาร์ค `row_state='DELETED'` + `deleted_at`
- **delete threshold:** ลบเกินเกณฑ์ (ต่อ source ตั้งใน `source_registry.delete_threshold_pct`) → กันไว้
  ยกเว้นรอบปิดบริษัท (`--closures` / `is_closing_run`) ที่ bypass แล้วมาร์ค `CLOSED`
- **freshness:** อัปเดต `ops.source_load_status` ใน transaction เดียวกับ merge + log

### snapshot รายเดือนของ unified — `NON_SAP_<yyyyMM>`

```powershell
py src\snapshot_unified.py --cycle 2027-01              # สร้าง (skip ถ้ามี)
py src\snapshot_unified.py --cycle 2027-01 --overwrite  # ทับ (atomic swap)
py src\snapshot_unified.py --cycle 2027-01 --force      # ข้าม guard ความครบ
```
- PK snapshot = `(source_key, company_code, business_key)` — รองรับหลาย source ในภาพเดียว
- guard ความครบ **ต่อคู่ (source, company)** จาก `routing_rule` (active, NON_SAP);
  คู่ที่ปิดสำเร็จแล้ว (`closed_from_cycle < cycle` และ `last_result='CLOSED'`) ไม่นับว่าต้องมา
- รอบปิด (`CLOSED`) ถือว่า "ครบ" เพราะมีแถว DELETED แล้ว
- exit code เหมือน snapshot.py เดิม (0 OK/SKIPPED, 2 BLOCKED, 1 FAILED)

### ยกเลิกหลังโหลด unified — compensation

```powershell
py src\cancel_unified.py --source-key SOURCE_B --company 1000 --cycle 2027-01 `
   --cancelled-by admin@contoso.com --reason "ส่งผิดรอบ"
```
- ยกเลิกได้ **เฉพาะ batch ล่าสุด** ของ (source, company); ถ้าไม่ใช่ล่าสุด → `NOT_LATEST_BATCH`
  (กันย้อน target ทับการเปลี่ยนแปลงของรอบที่ใหม่กว่า)
- compensation = soft-cancel (`is_active=0`, `row_state='CANCELLED'`, stamp cancel_*) ไม่ลบจริง
- recompute `ops.source_load_status` กลับไปเป็นผลสำเร็จก่อนหน้า (ข้ามทุก batch ที่เคยถูกยกเลิก)
  หรือกลับเป็น NEVER_LOADED ถ้าไม่มี → approve cycle เดิมซ้ำผ่าน cycle guard ได้

### ดู log / freshness / SLA

สคริปต์ (จัดรูปให้อ่านง่าย — log merge/closure + log snapshot + SLA + freshness ในที่เดียว):
```powershell
.\run\show-log.ps1                      # default filter = DEMO_
.\run\show-log.ps1 -Filter HR_POSITION
.\run\show-log.ps1 -Filter SOURCE_      # prefix match
```

หรือ query ตรง:
```sql
-- log การ merge / closure (ไม่เอา snapshot)
SELECT log_id, cycle_id, source_key, company_code, result,
       inserted_count, updated_count, deleted_count, nochange_count, post_snapshot, finished_at
FROM approval.scan_load_log WHERE result NOT LIKE 'SNAPSHOT%' ORDER BY log_id DESC;

-- log การ snapshot
SELECT log_id, cycle_id, result, active_before AS target_active,
       inserted_count AS snap_rows, error_message, finished_at
FROM approval.scan_load_log WHERE result LIKE 'SNAPSHOT%' ORDER BY log_id DESC;

-- สถานะความสดต่อ (source, company): NEVER_LOADED / CLOSED / FAILING / STALE / OK
SELECT * FROM ops.v_source_freshness ORDER BY freshness_flag, source_key, company_code;

-- ประวัติ SLA (รอบที่โหลดช้ากว่า expected_refresh_days)
SELECT * FROM ops.v_source_sla_history WHERE days_over_sla > 0 ORDER BY days_over_sla DESC;
```

> คู่มือดีไซน์เต็ม (merge/snapshot/log อธิบายทุกคอลัมน์ + flow) อยู่ที่ `docs/unified_operations_guide.md`

---

## 4. expire + resend — ทุกวัน (Flow 4)

```powershell
py src\expire_and_resend.py --dry-run                 # ดูแผนเฉยๆ (ไม่แก้ DB ไม่ส่งอะไร) ใช้ --no-send ถ้าต้องการให้แก้ DB แต่ไม่ยิง PA
py src\expire_and_resend.py                           # EXPIRED ใบเก่า + ส่งการ์ดใหม่ (ยิง PA จริง)
py src\expire_and_resend.py --source-key HR_POSITION  # จำกัดเฉพาะ source
```

---

## 5. ยกเลิกหลังอนุมัติ (Flow 5 — ถอดออกแล้ว)

Flow นี้ถูกถอดออกจากระบบแล้ว: ไม่มี `src/cancel_approval.py` และสถานะ `CANCELLED` /
`CANCELLED_REVERSED` ไม่มีอีก (ดู `sql/migrate_drop_cancel.sql`, README หัวข้อ state machine)
ถ้าส่งหรืออนุมัติผิดรอบ ให้ส่งการ์ดใหม่แทน (resubmit) — ปัจจุบัน resubmit ยังไม่มี entry point ที่สั่งได้จริง
(ดู `docs/flow_reference.md`)

---

## 6. จัดการผู้อนุมัติ

```powershell
py src\manage_approver.py show
py src\manage_approver.py show --source-key HR_POSITION

py src\manage_approver.py change-approver --source-key HR_POSITION --routing-value 1000 `
   --approver-upn new.boss@contoso.com --changed-by me@contoso.com

py src\manage_approver.py add --source-key HR_POSITION --routing-value 2000 `
   --approver-upn boss2@contoso.com --target-table dbo.hr_position_target

py src\manage_approver.py set-inactive --source-key HR_POSITION --routing-value 2000
```
เปลี่ยนที่นี่ที่เดียว → การส่งการ์ดรอบถัดไปใช้ค่าใหม่อัตโนมัติ

---

## 7. ดูสถานะใน DB

ใช้สคริปต์ช่วย:
```powershell
.\run\status.ps1
```
หรือ query เองใน DBeaver:
```sql
-- สถานะคำขออนุมัติ (responder_role = OWNER/ADMIN, escalated_at = ถูก escalate เมื่อไหร่)
-- waiting = PENDING รอใครกด, action = SENT/RESEND/EXPIRED/RESPONDED
SELECT cycle_id, request_id, status, action, waiting, card_version, load_status,
       responder_role, escalated_at, expires_at
FROM approval.approval_status ORDER BY updated_at DESC;

-- ใครกด approve แล้ว (รวม admin ที่กดแทน) — ดูจาก log callback ที่ COMPLETED
SELECT cycle_id, request_id, decision, responded_by, responder_role,
       acted_on_behalf_of, responded_at
FROM approval.approval_log
WHERE processing_status = 'COMPLETED'
ORDER BY responded_at DESC;

-- ข้อมูลใน target (รวมแถว DELETED ที่ track การลบ)
SELECT company_code, position_id, employee_name, is_active, row_state, cycle_id
FROM dbo.hr_position_target ORDER BY row_sk DESC;

-- log การ merge แต่ละรอบ (insert/update/delete/nochange ต่อ company)
SELECT cycle_id, company_code, result,
       inserted_count, updated_count, deleted_count, nochange_count, finished_at
FROM approval.scan_load_log WHERE result NOT LIKE 'SNAPSHOT%' ORDER BY finished_at DESC;

-- log การ snapshot (SNAPSHOT / SKIPPED / BLOCKED / FAILED + forced)
SELECT cycle_id, result, inserted_count AS rows_snapshot, error_message, finished_at
FROM approval.scan_load_log WHERE result LIKE 'SNAPSHOT%' ORDER BY finished_at DESC;

-- ดู snapshot เดือนหนึ่ง (เช่น ต.ค. 2026)
SELECT * FROM dbo.NON_SAP_202610;
```

ดู log merge ด้วยสคริปต์:
```powershell
.\run\scanlog.ps1                 # 20 รอบล่าสุด
.\run\scanlog.ps1 -Cycle 2027-01  # เฉพาะ cycle
```

---

## 8. ตั้งให้รันเองอัตโนมัติ (scheduler)

เปิด PowerShell **แบบ Run as Administrator** ครั้งเดียว:
```powershell
cd c:\2026\Kiro\project\team_approval_poc
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
```
→ ลงทะเบียน 2 งาน:
- `ApprovalExpireResendDaily` — expire+resend ทุกวัน 06:00
- `ApprovalUnifiedMonthly` — วันที่ 1 เวลา 03:00: scan APPROVED → merge **ทุก source** เข้า
  `non_sap_target` → ปิดบริษัท → snapshot `NON_SAP_<yyyyMM>`

log ที่ `scheduler\logs\` · ถอน: `... register_tasks.ps1 -Unregister`
ปรับเวลา/วันของ unified: `-UnifiedTime 03:30 -UnifiedDay 1`

> **เลิกใช้แล้ว:** task HR เดิม `ApprovalScanLoadMonthly` (scan_load → hr_position_target) ถูกถอดออก
> — HR_POSITION ไหลผ่าน scan_unified เข้า `non_sap_target` เหมือน source อื่น (ตารางเดียว).
> `scan_load.py` / `run_monthly_scan.ps1` ยังเก็บเป็น legacy (รันมือได้ ไม่ schedule)
>
> งานรายเดือน (`run_monthly_unified.ps1`) เรียก `scan_unified.py` ที่ทำครบในตัว:
> scan APPROVED → merge ทุก source → closures → snapshot (snapshot ทำต่อเฉพาะเมื่อไม่มี merge/closure fail)

---

## ทางลัด (โฟลเดอร์ run/)

| สคริปต์ | ทำอะไร |
|---|---|
| `run\send.ps1` | ส่งการ์ด (Flow 1) — ส่ง arg ต่อให้ send_card.py |
| `run\callback.ps1` | เปิด callback endpoint (uvicorn) |
| `run\scan.ps1` | รัน scan/load (merge วันที่ 1) ต่อ cycle |
| `run\snapshot.ps1` | สร้าง snapshot `NON_SAP_<yyyyMM>` (`-Cycle` `-Overwrite` `-Force`) |
| `run\scanlog.ps1` | ดู log การ merge (scan_load_log) |
| `run\status.ps1` | พิมพ์สถานะคำขอ + แถว target ล่าสุด |
| `run\demo-merge.ps1` | demo merge+log HR ด้วยข้อมูลจริง (insert → update+delete → โชว์ target+log) |
| `run\demo-unified.ps1` | demo unified ครบวงจร (DEMO_* → merge→closures→snapshot, **ไม่ลบข้อมูล**) |
| `run\show-log.ps1` | ดู log unified (merge/closure/snapshot + freshness + SLA) ต่อ source |
| `run\unified.ps1` | รัน unified merge (-SourceKey/-Company \| -All \| -Closures) |
| `run\demo.ps1` | demo ครบวงจร: ส่งการ์ด expiry 0 → expire+resend (ได้ 2 ใบใน Teams) |

ตัวอย่าง:
```powershell
.\run\send.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-11
.\run\scan.ps1 -Cycle 2027-01 -DryRun   # ดูแผน merge
.\run\scan.ps1 -Cycle 2027-01           # merge จริง
.\run\scanlog.ps1                       # ดู log การ merge
.\run\status.ps1
.\run\demo-merge.ps1                    # demo merge + track delete + log (ข้อมูลจริง, cleanup เอง)
.\run\demo.ps1          # ยิง PA จริง (ได้การ์ดใน Teams)
.\run\demo.ps1 -DryRun  # ไม่ยิง PA (ดู flow เฉย ๆ)
```

> ถ้ารัน .ps1 แล้วติด "running scripts is disabled" ให้สั่งนำหน้า:
> `Set-ExecutionPolicy -Scope Process -Bypass -Force` แล้วค่อยรันสคริปต์

---

## ทดสอบเร็ว — เห็นครบวงจรใน 2 คำสั่ง

```powershell
py src\send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11 --expiry-hours 0
py src\expire_and_resend.py --source-key HR_POSITION
```
→ ได้การ์ด 2 ใบใน Teams (v1 แล้ว resend เป็น v2) = พิสูจน์ Flow 1 + Flow 4 ยิง PA จริง
(หรือใช้ `.\run\demo.ps1` ทำให้ทั้งหมดในคำสั่งเดียว)

---

## รันเทสต์ทั้งหมด (ตรวจว่าระบบยังทำงาน)

```powershell
py tests\_run_all.py                  # รันทุกชุด สรุปผลลง _runall_result.txt (87/87)
```

> **macOS:** ถ้าต่อ DB แล้วเจอ `OpenSSL library could not be loaded` ให้ชี้ไป OpenSSL 3
> ก่อนรัน (ODBC Driver 18 รองรับ OpenSSL 1.0/1.1/3.0 เท่านั้น ไม่รองรับ 4.x):
> ```bash
> DYLD_LIBRARY_PATH="/opt/homebrew/opt/openssl@3/lib" python tests/_run_all.py
> ```
> ถ้ายังไม่มี openssl@3: `brew install openssl@3`

หรือรันทีละชุด:
```powershell
py tests\test_store_azuresql.py       # state machine 7/7
py tests\test_callback_endpoint.py    # callback 6/6
py tests\test_scan_load.py            # scan/load 12/12
py tests\test_scan_load_log.py        # scan_load_log 4/4
py tests\test_expire_and_resend.py    # Flow 4 5/5
py tests\test_snapshot.py             # snapshot 8/8
py tests\test_unified.py              # unified merge/snapshot/freshness 22/22
py tests\test_scan_unified.py         # unified scan 8/8
py tests\test_approval_snapshot.py    # approval snapshot 15/15
```

---

## ปัญหาที่เจอบ่อย

| อาการ | สาเหตุ / วิธีแก้ |
|---|---|
| ยิง PA แล้ว `CERTIFICATE_VERIFY_FAILED` | อยู่หลัง proxy/SSL-inspection — ต้องมี `truststore` (`pip install truststore`) ให้ใช้ Windows cert store |
| ต่อ DB ไม่ได้ / timeout | firewall Azure SQL ไม่ได้เปิด IP เครื่อง — เพิ่มใน Azure Portal → Networking |
| `OpenSSL library could not be loaded` (macOS) | ODBC Driver 18 ไม่รองรับ OpenSSL 4.x — รันโดยนำหน้าด้วย `DYLD_LIBRARY_PATH="/opt/homebrew/opt/openssl@3/lib"` (ลง `brew install openssl@3` ถ้ายังไม่มี) |
| `POWER_AUTOMATE_FLOW_URL` ไม่ตั้ง | ใส่ใน `.env` หรือใช้ `--dry-run` |
| การ์ดไม่เข้า Teams | PA flow ปิดอยู่ / Condition ใน flow ชี้ action ที่ลบไป |
| รัน .ps1 ไม่ได้ (scripts disabled) | `Set-ExecutionPolicy -Scope Process -Bypass -Force` ก่อน |
