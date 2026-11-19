# Team Approval POC — Azure SQL edition (ไม่ผูก Databricks)

ย้าย **Approval Card system** ออกจาก Databricks มารันบน **เครื่อง local / VM + Azure SQL**
โดยคงพฤติกรรม (state machine + flow) เดิมไว้ทุกอย่าง

- state เก็บใน **Azure SQL** (แทน Delta)
- โค้ดรันด้วย **Python ธรรมดา** + pyodbc (แทน Databricks notebook / spark)
- การ์ดยังส่งผ่าน **Power Automate → Teams** เหมือนเดิม

> โปรเจกต์ต้นทาง (Databricks เดิม) อยู่ที่ `../databricks_teams_approval_poc-master`

> **โครงสร้างข้อมูลปัจจุบัน (WIDE):** ตารางปลายทางและ snapshot มีคอลัมน์เหมือนตารางใน `datatank_thai.hr` ตรงๆ
> (non-SAP 69 คอลัมน์ → `dbo.non_sap_target`, SAP 312 คอลัมน์ → `dbo.sap_target`) แทนแนวคิด "7 คอลัมน์ + JSON" เดิม
> อ่าน **[docs/wide_layout.md](docs/wide_layout.md)** ก่อน — เอกสารเก่าที่พูดถึง `dbo.ods_*`, `src.v_*` หรือ "canonical 7 คอลัมน์"
> คือโครงเดิม (legacy) ซึ่งตารางย้ายไปชื่อ `*_old7`

---

## สถานะ: ครบทุก flow หลัก ทดสอบกับ Azure SQL จริงแล้ว

```
                      ┌─────────────── Azure SQL (approval schema) ───────────────┐
                      │ approval_status · approval_log · scan_load_log │
                      │ source_registry · routing_rule · target_field_map          │
                      └────────────────────────────────────────────────────────────┘
Flow 1  send_card ──► Power Automate ──► Teams card ──► กด Approve/Reject
                                                           │
Flow 2  callback_app ◄──── Power Automate POST ◄───────────┘   (status=APPROVED, audit=COMPLETED)
Flow 4  expire_and_resend  (รายวัน) : PENDING หมดอายุ → EXPIRED → resend v+1 (ยิง PA จริง)
escal   escalate_to_admin  (รายวัน) : ใกล้วันที่ 1 + owner ยังไม่กด → ส่งให้ admin กดแทน (owner ยังกดได้)
export  sharepoint_export  : export source → Excel ขึ้น SharePoint (ปุ่ม View records)
admin   manage_approver    : เปลี่ยน/เพิ่ม/ปิด ผู้อนุมัติ/admin ที่ routing_rule

── โซน A (unified) = flow หลัก: รวม 20+ source ลงตารางเดียว dbo.non_sap_target (กันปนด้วย source_key) ──
scan    scan_unified       : วันที่ 1 scan APPROVED → merge ทุก source เข้า non_sap_target → closures → snapshot
unified unified_load       : engine merge snapshot (ภาพ hr.v_* ตอนส่งการ์ด) → non_sap_target / sap_target แบบ WIDE
                             (scope source_key, ตรวจคอลัมน์ตรงกับตาราง, cycle guard, track delete, closure batch,
                             freshness → ops.source_load_status) · เส้นทาง CANONICAL เดิมอ่าน dbo.ods_<SOURCE> → *_old7 (legacy)
snapshot snapshot_unified  : snapshot non_sap_target / sap_target → NON_SAP_<yyyyMM> / SAP_<yyyyMM> (PK 3 คอลัมน์, guard ต่อคู่)
freshness ops.v_source_freshness / ops.v_source_sla_history : NEVER_LOADED/CLOSED/FAILING/STALE/OK + SLA

── legacy (ไม่ schedule แล้ว แต่รันมือได้): HR แยกตาราง ──
scan    scan_load          : [legacy] scan APPROVED → hr_position_target (HR ย้ายไปใช้ scan_unified แล้ว)
snapshot snapshot          : [legacy] snapshot hr_position_target
```

> คู่มือดีไซน์ + วิธีดู log ของโซน A อยู่ที่ `docs/unified_operations_guide.md`

| Flow / ส่วน | ไฟล์ | เทสต์ | ยืนยันจริง |
|---|---|---|---|
| ส่งการ์ด (Flow 1) | `src/send_card.py`, `card_builder.py`, `pa_client.py` | — | ยิง PA 202 → การ์ดเข้า Teams |
| callback (Flow 2) | `src/callback_app.py`, `audit_store.py` | `test_callback_endpoint.py` 6/6 | E2E จริงผ่าน tunnel |
| expire+resend (Flow 4) | `src/expire_and_resend.py` | `test_expire_and_resend.py` 5/5 | resend ยิง PA 202 จริง |
| escalate to admin | `src/escalate_to_admin.py` | — | รอทดสอบ runtime (DB timeout ชั่วคราว) |
| **scan วันที่ 1 (โซน A)** | `src/scan_unified.py` → `dbo.non_sap_target` | `test_scan_unified.py` 8/8 | scan APPROVED → merge ทุก source → snapshot |
| scan/load (legacy HR) | `src/scan_load.py` → `hr_position_target` | `test_scan_load.py` 12/12 | insert/update/delete/guards (ไม่ schedule แล้ว) |
| scan/load audit log | `scan_load_log` | `test_scan_load_log.py` 4/4 | 1 แถว/company: ins/upd/del/nochange |
| monthly snapshot (legacy HR) | `src/snapshot.py` → `NON_SAP_<yyyyMM>` | `test_snapshot.py` | guard ความครบ + atomic swap + 3-group alert |
| **unified merge engine (โซน A)** | `src/unified_load.py` → `dbo.non_sap_target` | `test_unified.py` 29/29 | กันปน source + closure + cycle guard |
| **unified snapshot** | `src/snapshot_unified.py` → `NON_SAP_<yyyyMM>` | `test_unified.py` (รวม) | PK 3 คอลัมน์ + guard ต่อคู่ |
| **freshness / SLA** | `ops.v_source_freshness`, `ops.v_source_sla_history` | `test_unified.py` (รวม) | NEVER_LOADED/CLOSED/FAILING/STALE/OK |
| data layer (state machine) | `src/approval_store.py` | `test_store_azuresql.py` 9/9 | — |
| config (source/routing) | `src/config_store.py` | — | — |
| SharePoint export | `src/sharepoint_export.py` | — | export 7 แถวจริง |
| approver admin | `src/manage_approver.py` | — | show จริง |
| scheduler | `scheduler/*.ps1` | — | dry-run OK |

---

## โครงสร้างโฟลเดอร์

```
team_approval_poc/
├─ README.md                 ← ไฟล์นี้
├─ requirements.txt          ← dependency (pyodbc, fastapi, truststore, msal ฯลฯ)
├─ .env.example              ← template connection + config (คัดลอกเป็น .env)
├─ .gitignore
├─ sql/
│  ├─ schema.sql             ← 5 ตารางหลัก (status/audit/config v3)
│  ├─ seed_source_hr.sql     ← source ตัวอย่าง dbo.hr_position + status_col
│  ├─ target_hr_position.sql ← target table + migrate status (load_status; status.load_batch_key ถอดแล้ว)
│  ├─ migrate_scan_load_log_collation.sql ← โซน A: scan_load_log + source_key(CS_AS)/source_as_of/post_snapshot
│  ├─ non_sap_target.sql     ← [legacy] ตารางรวมแบบ 7 คอลัมน์ → dbo.non_sap_target_old7 (sap_target.sql → sap_target_old7)
│  ├─ migrate_registry_layout.sql ← เพิ่ม source_registry.layout (WIDE / CANONICAL)
│  ├─ wide_non_sap.sql       ← ★ ตาราง WIDE ของ non-SAP: dbo.non_sap_target + approval.approval_snapshot_non_sap
│  ├─ wide_sap.sql           ← ★ ตาราง WIDE ของ SAP: dbo.sap_target + approval.approval_snapshot_sap
│  ├─ ods_sources.sql        ← โซน A: ตาราง ODS canonical (ods_hr_position/ods_source_b/ods_source_c)
│  ├─ ods_source_template.sql← โซน A: template เพิ่ม source ใหม่ (ตาราง ODS canonical + register ชี้ตรง)
│  ├─ ops_freshness.sql      ← โซน A: ops.source_load_status + v_source_freshness + v_source_sla_history
│  └─ approval_snapshot.sql  ← snapshot ตอนส่งการ์ด (approval_snapshot_header + approval_snapshot)
├─ scripts/
│  ├─ _db.py                 ← connection helper (เลือก ODBC driver, อ่าน .env)
│  ├─ connect_test.py        ← ทดสอบต่อ Azure SQL
│  ├─ apply_schema.py        ← รัน schema.sql อัตโนมัติ
│  └─ seed_config.py         ← seed source_registry + routing_rule (HR_POSITION/1000)
├─ src/
│  ├─ approval_store.py      ← state machine (pyodbc + T-SQL)
│  ├─ config_store.py        ← อ่าน source_registry + routing_rule + นับ breakdown
│  ├─ audit_store.py         ← idempotency + audit ของ callback
│  ├─ callback_app.py        ← FastAPI endpoint รับผล approve/reject (Flow 2)
│  ├─ card_builder.py        ← ปั้น Adaptive Card payload
│  ├─ pa_client.py           ← ยิง Power Automate (truststore + retry)
│  ├─ send_card.py           ← Flow 1 orchestrator
│  ├─ expire_and_resend.py   ← Flow 4 (รายวัน)
│  ├─ scan_load.py           ← [legacy] scan HR → hr_position_target (ใช้ scan_unified แทนแล้ว)
│  ├─ snapshot.py            ← [legacy] snapshot hr_position_target
│  ├─ manage_approver.py     ← จัดการ approver ที่ routing_rule
│  ├─ sharepoint_export.py   ← export source → Excel → SharePoint
│  ├─ scan_unified.py        ← โซน A: วันที่ 1 scan APPROVED → merge ทุก source → closures → snapshot
│  ├─ unified_load.py        ← โซน A: merge snapshot → non_sap_target (กันปน source_key)
│  ├─ snapshot_unified.py    ← โซน A: snapshot non_sap_target → NON_SAP_<yyyyMM>
│  └─ snapshot_source.py     ← clone ODS ตอนส่งการ์ด → approval_snapshot (ผู้อนุมัติเห็นชุดไหน merge ชุดนั้น)
├─ run/                      ← สคริปต์ช่วยรัน (ดู HOW_TO_RUN.md)
│  ├─ send.ps1 / callback.ps1 / status.ps1
│  ├─ scan.ps1 / scanlog.ps1 ← รัน merge HR เดิม + ดู log การ merge
│  ├─ unified.ps1            ← รัน unified merge (-SourceKey/-Company | -All | -Closures)
│  ├─ show-log.ps1           ← ดู log unified (merge/snapshot + freshness + SLA) ต่อ source
│  ├─ demo.ps1               ← demo ส่งการ์ด + expire/resend
│  ├─ demo-merge.ps1         ← demo merge+log HR (insert/update/delete/track) ข้อมูลจริง
│  └─ demo-unified.ps1       ← demo unified ครบวงจร (DEMO_* → merge→closures→snapshot, ไม่ลบ)
├─ scheduler/
│  ├─ run_daily_expire.ps1   ← wrapper Flow 4 + log
│  ├─ run_monthly_scan.ps1   ← wrapper scan HR เดิม + snapshot + log
│  ├─ run_monthly_unified.ps1 ← wrapper unified merge-all + closures + snapshot_unified + log
│  ├─ register_tasks.ps1     ← ลงทะเบียน Windows Task Scheduler (3 งาน)
│  └─ README.md              ← วิธีตั้ง schedule
├─ docs/
│  ├─ design_scan_load.md         ← design doc ของ scan/load (track การลบ)
│  ├─ design_unified_target.md    ← design doc โซน A (รวม 20+ source ลง non_sap_target)
│  ├─ unified_operations_guide.md ← คู่มือดีไซน์ merge/snapshot/log + วิธีดู log (โซน A)
│  ├─ schema_reference.md         ← อธิบายทุกตาราง/ทุกคอลัมน์ + หลักการ merge/snapshot
│  ├─ flow_reference.md           ← อธิบายแต่ละ flow (ส่งการ์ด, callback, expire, escalate, retention)
│  ├─ callback_tunnel_setup.md    ← วิธีเปิด callback + ngrok และการตรวจสิทธิ์ผู้กด
│  └─ test_results_events.md      ← ผลทดสอบรายเหตุการณ์ (ส่ง/กด/ซ้ำ/หมดอายุ/การ์ดเก่า/job)
├─ HOW_TO_RUN.md             ← คู่มือรันทีละ flow
└─ tests/                    ← เทสต์ที่รันกับ Azure SQL จริง
```

---

## เริ่มต้น (ทำตามลำดับ)

### ก้าว 0 — เตรียมเครื่อง
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
แนะนำลง **ODBC Driver 18 for SQL Server** (`winget install Microsoft.msodbcsql.18`).
ถ้าไม่มี โค้ดจะ fallback ไปใช้ driver "SQL Server" เก่าที่มากับ Windows ได้ (ช้ากว่า + คืน
DATETIME2 เป็น string ซึ่ง data layer รองรับแล้ว).

### ก้าว 1 — ตั้งค่า connection + config
```powershell
Copy-Item .env.example .env
# แก้ .env: AZURE_SQL_* , APPROVAL_APPROVER_UPN, CALLBACK_TOKEN,
#          POWER_AUTOMATE_FLOW_URL, SP_* (ถ้าใช้ export)
```
> `.env` ถูก gitignore — ห้าม commit ค่าจริง

### ก้าว 2 — เปิด firewall Azure SQL
Azure Portal → SQL Server → Networking → Add client IPv4 → Save
> ⚠️ ถ้าอยู่หลัง proxy/VPN, IP ที่ Python ออกอาจไม่ตรงกับที่ DBeaver ใช้ — ต้องเพิ่ม IP
> ของ egress จริง (เคยเจอ IP สวิงระหว่างทดสอบ)

### ก้าว 3 — สร้าง schema + seed
```powershell
py scripts/connect_test.py        # ควรเห็น Connected OK
py scripts/apply_schema.py        # สร้าง 5 ตารางใต้ schema approval
# รัน sql/seed_source_hr.sql + sql/target_hr_position.sql ใน DBeaver (หรือดู scripts)
py scripts/seed_config.py         # seed source_registry + routing_rule (HR_POSITION/1000)

# โซน A (unified) — รัน SQL ตามลำดับ (idempotent, รันซ้ำได้):
#   1) sql/migrate_scan_load_log_collation.sql   (ต้องก่อน — เพิ่ม source_key CS_AS ใน log)
#   2) sql/non_sap_target.sql                     (legacy: สร้าง dbo.non_sap_target_old7 ให้เทสต์เดิม; sap_target.sql คู่กัน)
#   3) sql/ops_freshness.sql                      (ops.source_load_status + freshness views
#        + เพิ่มคอลัมน์ src_view/closed_from_cycle — ต้อง "ก่อน" ods_sources ที่ UPDATE src_view)
#   4) sql/ods_sources.sql                        (ตาราง ODS canonical + repoint src_view)
#   5) sql/approval_snapshot.sql                  (snapshot ตอนส่งการ์ด — header+rows;
#        ไฟล์มี SELECT รายงานสถานะ RCSI/snapshot isolation — ต้องเปิดก่อน deploy)
#   6) sql/migrate_registry_layout.sql            (คอลัมน์ source_registry.layout)
#   7) sql/wide_non_sap.sql, sql/wide_sap.sql     (★ ตาราง WIDE ที่ใช้จริง — ไม่ต้องมี hr ตอนติดตั้ง)
# แล้วลงทะเบียน source: py scripts/register_wide_source.py ... (ดู docs/wide_layout.md หัวข้อ 5)
```

### ก้าว 4 — ทดสอบว่าทุกอย่างทำงาน
```powershell
py tests/test_store_azuresql.py       # 9/9
py tests/test_callback_endpoint.py    # 6/6
py tests/test_scan_load.py            # 12/12
py tests/test_scan_load_log.py        # 4/4  (log การ merge)
py tests/test_snapshot.py             # snapshot NON_SAP_yyyyMM
py tests/test_expire_and_resend.py    # 5/5
py tests/test_unified.py              # โซน A: merge/snapshot/freshness
py tests/test_scan_unified.py         # โซน A: scan APPROVED → merge → snapshot 8/8
# หรือรันทุกชุดรวด: py tests/_run_all.py  (สรุปผลลง _runall_result.txt)
```

---

## วิธีรันแต่ละ flow

### Flow 1 — ส่งการ์ด
```powershell
# dry-run (ไม่ยิง PA — ปั้น card + register_send เท่านั้น)
py src/send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11 --dry-run

# ยิง PA จริง (ต้องตั้ง POWER_AUTOMATE_FLOW_URL)
py src/send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11

# export SharePoint + ปุ่ม View เปิดอัตโนมัติ (ล้ม = ส่งการ์ดไม่มีปุ่ม View)
# ตั้งค่า/ต้องมี app registration สำหรับ scheduler: docs/sharepoint_export_setup.md
py src/send_card.py --source-key HR_POSITION --routing-value 1000 --cycle 2026-11 --no-export-view   # ปิด export
```

### Flow 2 — callback endpoint (รับผล approve/reject)
```powershell
# รัน endpoint (dev)
py -m uvicorn callback_app:app --app-dir src --host 0.0.0.0 --port 8080
# ให้ Power Automate POST มาที่ /callback พร้อม Bearer = CALLBACK_TOKEN
# dev: expose ออกเน็ตด้วย tunnel (cloudflared/ngrok); prod: deploy บน VM + TLS
```

### Flow 4 — expire + resend (รายวัน)
```powershell
py src/expire_and_resend.py --dry-run                 # ดูแผนเฉยๆ (ไม่แก้ DB ไม่ส่งอะไร) ใช้ --no-send ถ้าต้องการให้แก้ DB แต่ไม่ยิง PA
py src/expire_and_resend.py                           # ยิง PA จริง (resend v+1)
py src/expire_and_resend.py --source-key HR_POSITION  # จำกัดเฉพาะ source
```

### scan/load — วันที่ 1 (merge หลัง approve + log)
```powershell
py src/scan_load.py --cycle 2027-01 --dry-run         # ดู plan
py src/scan_load.py --cycle 2027-01                   # โหลดเข้า target จริง
```
- merge: insert / update (เก็บเวอร์ชัน) / delete (เพิ่มแถว row_state='DELETED' ไม่ลบจริง)
- ทุกรอบเขียน audit ลง `approval.scan_load_log` (ins/upd/del/nochange ต่อ company)
- ดู log: `.\run\scanlog.ps1` หรือ `SELECT * FROM approval.scan_load_log`
- demo ข้อมูลจริง: `.\run\demo-merge.ps1` (insert → update+delete → โชว์ target+log → cleanup)

### snapshot รายเดือน — `NON_SAP_<yyyyMM>` (หลัง merge)
```powershell
py src/snapshot.py --cycle 2026-10              # skip ถ้ามีแล้ว
py src/snapshot.py --cycle 2026-10 --overwrite  # ทับ (atomic swap)
py src/snapshot.py --cycle 2026-10 --force      # ข้าม guard ความครบ (ยืนยันโดยคน)
```
- ถ่ายภาพ target (is_active=1) → `dbo.NON_SAP_<yyyyMM>` freeze รายเดือน
- guard: ทุก company ใน routing_rule (active) ต้องโหลดครบก่อน · exit 0=OK/SKIPPED, 2=BLOCKED, 1=FAILED
- log ลง `scan_load_log` (result ตระกูล SNAPSHOT*)

### จัดการ approver
```powershell
py src/manage_approver.py show
py src/manage_approver.py change-approver --source-key HR_POSITION --routing-value 1000 `
   --approver-upn new.boss@contoso.com --changed-by me@contoso.com
py src/manage_approver.py add --source-key HR_POSITION --routing-value 2000 `
   --approver-upn boss2@contoso.com --target-table dbo.hr_position_target
py src/manage_approver.py set-inactive --source-key HR_POSITION --routing-value 2000
```

---

## ตั้งให้รันอัตโนมัติ (scheduler)

ดู `scheduler/README.md` — ลงทะเบียน Windows Task Scheduler ให้:
- `expire_and_resend` รันทุกวัน 06:00
- `scan_load` รันวันที่ 1 ของเดือน 02:00

```powershell
# เปิด PowerShell แบบ Administrator
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
```

---

## state machine (approval_status)

4 สถานะ (ตรงกับ CHECK `CK_approval_status_status`):

```
register_send ─► PENDING ─► APPROVED ─► (scan โหลดเข้า target)
                    │
                    ├─► REJECTED ─┐
                    │             ├─► (resubmit) ─► PENDING (v+1)
                    └─► EXPIRED ──┘
```
- resend/resubmit = เพิ่ม `card_version` — การ์ดใบเก่าที่ถูกกดถือเป็น STALE_CARD
- resubmit ได้เฉพาะจาก state ที่จบแบบไม่สำเร็จ (REJECTED / EXPIRED)
- transition ที่ต้องกัน race (approve/expire ชนกัน) ใช้ conditional UPDATE + เช็ค rowcount
- ไม่มี flow cancel หลังอนุมัติ — ถ้าส่ง/อนุมัติผิดรอบ ใช้ resubmit ส่งการ์ดใหม่แทน
  (ดู `sql/migrate_drop_cancel.sql` ที่ถอด cancel + ลด status เหลือ 4 ค่า)

คอลัมน์ช่วย report (Power BI อ่านจาก `approval_status` ตรง ๆ ได้):
- `waiting` = การ์ด PENDING **รอใครกด** (UPN ที่การ์ดใบล่าสุดส่งไปหา: owner ปกติ / admin ตอน escalate)
  เป็น snapshot ตอนส่ง ล้างเป็น NULL เมื่อจบแล้ว — แยกจาก `responded_by` (= คนที่กดจริง)
- `action` = เหตุการณ์ล่าสุด: PENDING → `SENT` (ส่งครั้งแรก) / `RESEND` (ส่งซ้ำทุกแบบ รวม escalate),
  EXPIRED → `EXPIRED`, APPROVED/REJECTED → `RESPONDED`
- migration: `sql/migrate_waiting.sql`, `sql/migrate_action.sql`
### admin escalation (owner ไม่ว่าง → ส่งให้ admin ก่อนวันที่ 1)
`scan_unified` รันวันที่ 1 ดึงเฉพาะ APPROVED ถ้า owner ยังไม่กดใกล้ deadline งานจะตกรอบ.
job `src/escalate_to_admin.py` (scheduler รายวัน, self-gate ด้วย `ESCALATE_LEAD_DAYS`=1 วัน)
ส่งการ์ดให้ **admin** (`routing_rule.admin_upn`) กดแทนได้:
- escalate = **เพิ่มผู้กด ไม่ตัดสิทธิ์** — owner ยังกดได้ ใครกดก่อนได้ก่อน (optimistic lock เดิมกัน race)
- mark `escalated_at` (atomic กันส่งซ้ำ) + resend `card_version+1` ให้ admin (ป้าย Escalated)
- callback authz ยอมรับทั้ง owner และ admin; audit เก็บ `responder_role` (OWNER/ADMIN) +
  `acted_on_behalf_of` (ถ้า admin กด = UPN ของ owner) → ตอบได้ว่าใครกดจริง/กดแทนใคร
- seed admin: ตั้ง `APPROVAL_ADMIN_UPN` ใน `.env` แล้วรัน `scripts/seed_config.py`

---

## สิ่งที่ต้องทำก่อนขึ้น production (ยังไม่ทำใน POC)

- **Security**: regenerate `POWER_AUTOMATE_FLOW_URL` + `CALLBACK_TOKEN` (เคยหลุดตอนทดสอบ),
  deploy callback endpoint บน VM จริงพร้อม **TLS** (ตอนนี้ dev ใช้ tunnel ชั่วคราว)
- **ODBC Driver 18**: ลงให้ครบเพื่อ performance + DATETIME2 native (ตอนนี้ fallback ได้)
- **Auth**: เติม `approver_object_id` จริงใน routing_rule แล้วบังคับ auth ด้วย object_id
  ตอน callback (UPN เปลี่ยนได้)
- **routing_rule target_table**: seed เดิมชี้ `dbo.hr_position_scd2` แต่ scan/load เขียนลง
  `dbo.hr_position_target` — ตรวจ/จัดให้ตรงก่อนใช้จริง
- **Audit ประวัติ approver**: ทำ routing_rule เป็น SYSTEM_VERSIONED temporal table
  (แทน Delta time-travel เดิม) เพื่อย้อนดูว่า "ณ เวลาส่งการ์ด approver เป็นใคร"
- **นอก scope**: `Source → DQ → Staging` (งาน ingestion ก่อนถึง approval) — ไม่เคยอยู่ใน
  ขอบเขตโปรเจกต์ approval นี้
- **scan/load hardening**: idempotent เช็คจาก status แล้ว แต่ยังควรทบทวน generic loader /
  atomic surrogate key เมื่อเพิ่ม pipeline อื่นนอกจาก HR_POSITION
```
