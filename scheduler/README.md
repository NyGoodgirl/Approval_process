# Scheduler — รันระบบ approval อัตโนมัติ (Windows Task Scheduler)

ลงทะเบียน **5 task** ด้วย `register_tasks.ps1` แต่ละ task เรียก wrapper `.ps1` ในโฟลเดอร์นี้ และ wrapper เรียก Python ใน `src/`.
เวลาทั้งหมดคือเวลาของเครื่องที่ลงทะเบียน task (ออกแบบให้เป็นเวลาไทย). Task ใช้ `StartWhenAvailable` (ถ้าเครื่องปิดตอนถึงเวลา จะรันเมื่อเปิดเครื่อง).

## 5 task

| Task (ชื่อใน Task Scheduler) | เวลา | wrapper | Python ที่รัน | ทำอะไร | timeout ของ task |
|---|---|---|---|---|---|
| `ApprovalUnifiedMonthly` | **วันที่ 1 ของเดือน 03:00** | `run_monthly_unified.ps1` | `src/scan_unified.py --cycle <เดือนก่อนหน้า>` | โหลดการ์ด APPROVED ของรอบเข้า `non_sap_target`/`sap_target` → ปิดบริษัทที่ถึงรอบ → snapshot `NON_SAP_<yyyyMM>` / `SAP_<yyyyMM>` | 3 ชม. |
| `ApprovalRetentionDaily` | ทุกวัน 04:00 | `run_daily_retention.ps1` | `src/retention_purge.py` | ลบ `scan_load_log`, `approval_log` และ snapshot ตอนส่งการ์ดของคำขอที่จบแล้ว เมื่ออายุเกิน 365 วัน (ขั้นต่ำ 30) | 1 ชม. |
| `ApprovalSyncConfigDaily` | ทุกวัน 05:30 | `run_daily_sync_config.ps1` | `src/sync_routing_from_sharepoint.py` | อ่าน SharePoint List `Approver Config` → ตรวจ → หา/ลงทะเบียน source → เขียน `routing_rule` + `routing_rule_history` → เขียน `SyncStatus`/`SyncMessage` กลับ List | 1 ชม. |
| `ApprovalExpireResendDaily` | ทุกวัน 06:00 | `run_daily_expire.ps1` | `src/expire_and_resend.py` | การ์ด PENDING ที่เลย `expires_at` → EXPIRED แล้ว resend เป็น `card_version`+1 (ยิง Power Automate จริง); ตั้งแต่ 00:00 วันที่ 1 ของเดือนถัดจาก cycle ของการ์ด = LAPSED (EXPIRED ค้าง ไม่ resend) | 1 ชม. |
| `ApprovalSendMonthly` | **วันที่ 25 ของเดือน 06:30** | `run_monthly_send.ps1` | `src/send_monthly.py` | ส่งการ์ดใบแรกของรอบ (cycle = เดือนปัจจุบันตามเวลาไทย เช่น 25 พ.ย. → `2026-11`) ให้ทุกบริษัทที่ rule และ source active ข้ามบริษัทที่ปิดแล้ว (`closed_from_cycle <= cycle`) หรือมีการ์ดของรอบนี้แล้ว | 2 ชม. |

ลำดับในวันเดียวกัน: 03:00 unified (วันที่ 1) → 04:00 retention → 05:30 sync → 06:00 expire/resend → 06:30 send (วันที่ 25).
sync รันก่อนส่งการ์ดเสมอ เพื่อให้ owner/admin ใหม่มีผลในรอบนั้น. วันที่ 25 `expire` รันก่อน `send` จึงไม่แตะการ์ดที่เพิ่งส่ง.

task ที่เลิกใช้: `ApprovalEscalateAdminDaily` (เดิม `run_daily_escalate.ps1` → `escalate_to_admin.py`) — **เลิกใช้ (legacy)** เพราะการ์ดทุกใบ (ใบแรกวันที่ 25 และทุกใบที่ `expire_and_resend` ส่งซ้ำรายวัน) ส่งถึง owner และ admin พร้อมกันอยู่แล้ว ส่วน escalate ส่ง `card_version` ใหม่ให้ admin คนเดียว ทำให้การ์ดของ owner เป็น `STALE_CARD`. `register_tasks.ps1` ถอน task ชื่อนี้ออกให้ถ้ามี (เหมือน `ApprovalScanLoadMonthly`). `src/escalate_to_admin.py` และ `run_daily_escalate.ps1` ยังอยู่ในโฟลเดอร์ ใช้มือเท่านั้น และไม่มี job ตั้งเวลาเรียก. `escalate_to_admin.py` ปฏิเสธการทำงานจริง (`REFUSED`, exit 2) ถ้าไม่ใส่ `--i-know-this-is-legacy` ดังนั้น `run_daily_escalate.ps1` ถูกปฏิเสธด้วย ยกเว้นรันด้วย `-DryRun` (`--dry-run` ใช้ได้โดยไม่ต้องใส่ flag). คอลัมน์ `approval_status.escalated_at` ยังอยู่ใน schema แต่ไม่มี job ตั้งเวลาเขียนแล้ว.

task ที่เลิกใช้อีกตัว: `ApprovalScanLoadMonthly` (เดิม `run_monthly_scan.ps1` → `scan_load.py` → `hr_position_target`) — ไม่ลงทะเบียนแล้ว และ `register_tasks.ps1` ถอน task ชื่อนี้ออกให้ถ้าเคยติดตั้งไว้.
`run_monthly_scan.ps1` เก็บไว้เป็น **legacy (CANONICAL, only used by old tests)** ไม่ควรสั่งกับระบบจริง (เรียก `scan_load.py` + `snapshot.py` ของเส้นทาง 7 คอลัมน์เดิม).

## cycle ของ `run_monthly_unified.ps1`

การ์ดที่ส่งวันที่ 25 มี cycle = เดือนที่ส่ง และงาน unified รันวันที่ 1 ของเดือนถัดไป wrapper จึง **default `-Cycle` = เดือนก่อนหน้า**:
`(Get-Date -Day 1).AddMonths(-1).ToString("yyyy-MM")` ตามวันที่ของเครื่อง เช่น รันวันที่ `2026-12-01` ได้ `2026-11`.
ใส่ `-Cycle YYYY-MM` เพื่อบังคับ (ต้องตรง `^\d{4}-(0[1-9]|1[0-2])$` ไม่งั้น exit 1). ถ้ารันมือกลางเดือนโดยไม่ใส่ `-Cycle` จะได้เดือนก่อนหน้าเช่นกัน ไม่ใช่เดือนปัจจุบัน.
(คอมเมนต์บรรทัด `# cycle: default = เดือนปัจจุบัน` ในไฟล์ `.ps1` เป็นข้อความเก่า โค้ดบรรทัดถัดไปใช้เดือนก่อนหน้า.)
wrapper ของ send ใช้เดือนปัจจุบันตามเวลาไทยที่ Python คำนวณเอง (ไม่ส่ง `--cycle` ถ้าไม่ใส่ `-Cycle`).

## wrapper: พารามิเตอร์ exit code และ log

ทุก wrapper หา project root จากตำแหน่งไฟล์ (ไม่ใช้ `cd`), เลือก Python จาก `.venv\Scripts\python.exe` ก่อน ไม่มีจึงใช้ `py`,
รวม stdout+stderr ลง log พร้อมหัว (args, python, root) และท้าย (exit code) และคืน exit code ของ Python ตรงๆ ให้ Task Scheduler.

| wrapper | พารามิเตอร์ | `-DryRun` ส่งอะไรต่อ | exit code ของ Python | ไฟล์ log (`scheduler\logs\`) |
|---|---|---|---|---|
| `run_daily_sync_config.ps1` | `-DryRun`, `-DeactivateMissing` | `--dry-run` = ไม่เขียน DB/List | 0 ปกติ, 1 มีแถว List ถูกปฏิเสธ, 2 ล้มเหลว | `sync_config_<yyyy-MM-dd_HHmmss>.log` |
| `run_monthly_send.ps1` | `-DryRun`, `-Cycle` | `--dry-run` = แสดงแผน ไม่ส่งการ์ด | 0 ปกติ, 1 มีบริษัทส่งไม่สำเร็จ, 2 fatal / cycle ผิดรูปแบบ | `send_monthly_<stamp>.log` |
| `run_daily_expire.ps1` | `-DryRun`, `-SourceKey` | `--dry-run` = **ดูแผนเฉยๆ ไม่แก้ DB ไม่ส่ง** | 0 ปกติ, 1 มี resend ล้ม (การ์ดค้าง `EXPIRED` ไม่ retry เอง; ดู `errors[].fix` ใน log = คำสั่ง `resubmit_card` ที่ต้องรัน) | `expire_<stamp>.log` |
| `run_monthly_unified.ps1` | `-Cycle`, `-DryRun`, `-NoSnapshot` | `--dry-run` = ไม่เขียน target/ไม่ mark/ไม่ปิดบริษัท/ไม่ snapshot (exit 0 เสมอ) | 0 ปกติ, 1 merge/closure/snapshot ล้ม (เมื่อมี fail จะข้าม snapshot), 2 snapshot `BLOCKED` | `unified_scan_<cycle>_<stamp>.log` |
| `run_daily_retention.ps1` | `-DryRun`, `-Days` | `--dry-run` = นับอย่างเดียว | 0 ปกติ, 1 error หรือ `-Days` < 30 | `retention_<stamp>.log` |

- wrapper ไม่เปิด flag ที่ใช้เฉพาะทดสอบ/ผู้ดูแล: `--no-send`, `--now`, `--force`, `--lead-days`, `--expiry-hours`, `--cutoff`, `--overwrite` (snapshot) — ต้องเรียก `py src/<ไฟล์>.py` เอง.
  โดยเฉพาะ `scan_unified` ผ่าน wrapper **ไม่ส่ง `--force`/`--overwrite` ให้ snapshot เด็ดขาด** (ให้คนตัดสินใจเมื่อ `BLOCKED`).
- `run_monthly_unified.ps1` แสดงคำเตือนแยกเมื่อ exit 2 ("snapshot ถูก BLOCKED ... ตามงานหรือรัน `snapshot_unified.py --force`") และเมื่อ exit อื่นที่ไม่ใช่ 0.
- `run_daily_expire.ps1` แสดงคำเตือนเมื่อ exit ไม่ใช่ 0 (มีการ์ดที่ resend ล้มและค้าง `EXPIRED`): ดู `errors[].fix` ใน log แล้วรันคำสั่ง `resubmit_card` นั้นหลังแก้สาเหตุ.
- log ไม่ถูก rotate/ลบอัตโนมัติ (ตอนนี้ในโฟลเดอร์มีไฟล์ทดสอบเก่าอยู่ไม่กี่ไฟล์).

## ลงทะเบียน / ถอน task

เปิด PowerShell แบบ Administrator (ต้องมีสิทธิ์ `Register-ScheduledTask`):

```powershell
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
# ปรับเวลา/วัน (ค่าเริ่มต้นคือตารางด้านบน)
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 `
    -SyncConfigTime 05:30 -SendTime 06:30 -SendDay 25 -ExpireTime 06:00 `
    -UnifiedTime 03:00 -UnifiedDay 1 -RetentionTime 04:00
# ถอนทั้งหมด (รวม ApprovalScanLoadMonthly / ApprovalEscalateAdminDaily เดิมถ้ายังค้าง)
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 -Unregister
```

สคริปต์ idempotent: ถ้ามี task ชื่อเดิมจะถอนแล้วสร้างใหม่. Task รันด้วย user ปัจจุบัน (`RunLevel Limited`) ต้องอ่าน `.env` ได้ และออก network ไป Azure SQL, Power Automate, Microsoft Graph ได้.

```powershell
Get-ScheduledTask -TaskName ApprovalSyncConfigDaily, ApprovalExpireResendDaily, ApprovalSendMonthly, ApprovalUnifiedMonthly, ApprovalRetentionDaily
Start-ScheduledTask -TaskName ApprovalExpireResendDaily     # สั่งรันทันที (ยิง Power Automate จริง!)
```

## รัน wrapper มือ (Windows)

```powershell
# ทดสอบ wrapper ปลอดภัย (ไม่ส่ง ไม่เขียน)
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_sync_config.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_send.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -DryRun            # เดือนก่อนหน้า
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_retention.ps1 -DryRun

# รันจริง (ผลกระทบจริง)
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_sync_config.ps1                  # เขียน routing_rule + List
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_send.ps1 -Cycle 2026-11        # ส่งการ์ดถึง owner/admin จริง
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1 -SourceKey SAP_0740
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -Cycle 2026-11
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -Cycle 2026-11 -NoSnapshot
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_retention.ps1 -Days 365
```

บน macOS/Linux ไม่มี wrapper ที่ใช้ได้ (path ของ wrapper เป็น `.venv\Scripts\python.exe` / `py`) ให้เรียก Python ตรง โดยบน macOS ต้องตั้ง `DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib`:

```bash
.venv/bin/python src/sync_routing_from_sharepoint.py [--dry-run]
.venv/bin/python src/send_monthly.py [--cycle 2026-11] [--dry-run]
.venv/bin/python src/expire_and_resend.py [--dry-run | --no-send] [--now 2026-12-01T03:00:00+07:00]
.venv/bin/python src/resubmit_card.py --source-key K --routing-value C --cycle 2026-11 [--dry-run | --no-send] [--expiry-hours N]   # มือเท่านั้น (ดูหัวข้อถัดไป)
.venv/bin/python src/scan_unified.py --cycle 2026-11 [--cutoff 2026-12-01T00:00:00+07:00] [--dry-run] [--no-snapshot]
.venv/bin/python src/retention_purge.py [--days 365] [--dry-run]
```

## ส่งการ์ดใหม่หลัง REJECTED / EXPIRED (`resubmit_card.py`, มือเท่านั้น)
ไม่มี task ตั้งเวลา เพราะการ์ดที่ถูก reject แปลว่าต้องตรวจ/แก้ข้อมูลใน hr ก่อน ผู้ดูแลรันเอง:
`py src/resubmit_card.py --source-key K --routing-value C --cycle YYYY-MM [--dry-run | --no-send] [--expiry-hours N]`
(`--dry-run` = ดูแผน สถานะ `PLANNED` ไม่แก้ DB; `--no-send` = ทำงาน DB แต่ไม่เรียก Power Automate ใช้ทดสอบ).
ผลลัพธ์: `RESUBMITTED`, `PLANNED`, `NOT_FOUND`, `NOT_RESUBMITTABLE` (PENDING/APPROVED), `RACE_LOST`; exit 0 = RESUBMITTED/PLANNED, 1 = อื่นๆ, 2 = error.
หลังการ์ดใหม่ถูก approve ให้รัน `scan_unified --cycle <รอบเดิม>` ซ้ำ และถ้ามี snapshot ของเดือนนั้นแล้วให้ `snapshot_unified.py --overwrite`. rule ของบริษัทต้อง active.
## ข้อควรรู้ / production

- ตัวตนที่รัน task ต้องเข้าถึง `.env` (Azure SQL, `POWER_AUTOMATE_FLOW_URL`, `SP_*`, `CALLBACK_TOKEN` ไม่จำเป็นสำหรับ scheduler) และผ่าน firewall/proxy ได้.
  บน VM จริงควรตั้ง "run whether user is logged on or not" + service account (แก้ `register_tasks.ps1` เพิ่ม `-LogonType Password`/`-RunLevel Highest` ตามนโยบาย).
- งานที่ยิง Power Automate (`send`, `expire`) ใช้ `pa_client.py` ที่ใช้ `truststore` (Windows cert store) VM ต้องมี root CA ของ proxy ใน cert store.
- export Excel ขึ้น SharePoint ใน scheduler ต้องใช้ Graph app-only (`SP_CLIENT_ID` + `SP_CLIENT_SECRET`); โหมด device-flow ใช้ไม่ได้เมื่อไม่มี terminal (export ล้ม การ์ดยังส่งโดยไม่มีปุ่ม View).
- งาน callback (`uvicorn callback_app:app`) **ไม่อยู่ใน scheduler นี้** ต้องรันเป็นบริการแยก (ดู `docs/callback_tunnel_setup.md`).
- ข้อมูลแต่ละ flow, ตารางที่แตะ และ exit code ละเอียด: `docs/flow_reference.md`.
