# Scheduler — รันระบบ approval อัตโนมัติ (Windows Task Scheduler)

ทำให้งานประจำรันเองโดยไม่ต้องสั่งมือ:

| งาน | สคริปต์ | ตารางเวลา | ทำอะไร |
|---|---|---|---|
| **sync approver config** | `run_daily_sync_config.ps1` | ทุกวัน 05:30 | อ่าน SharePoint List `Approver Config` → ตรวจ → เขียน `routing_rule` (ดู `docs/sharepoint_config_list_setup.md`) |
| **ส่งการ์ดใบแรก** (Flow 1) | `run_monthly_send.ps1` | วันที่ 25 ของเดือน 06:30 | ส่งการ์ดรอบเดือนนั้น (25 พ.ย. → รอบ `2026-11`) ให้ทุกบริษัทที่ active ข้ามบริษัทที่ปิดแล้วหรือส่งรอบนี้ไปแล้ว |
| **expire + resend** (Flow 4) | `run_daily_expire.ps1` | ทุกวัน 06:00 | หาการ์ด PENDING ที่หมดอายุ → EXPIRED แล้ว resend ใบใหม่ (ยิง Power Automate จริง) |
| **escalate to admin** | `run_daily_escalate.ps1` | ทุกวัน 07:00 | ถ้า owner ยังไม่กดใกล้วันที่ 1 (ภายใน `ESCALATE_LEAD_DAYS`=1 วัน) → ส่งการ์ดให้ admin กดแทน (ยิง PA จริง). job self-gate: วันที่ไม่เข้าหน้าต่างจะไม่ทำอะไร |
| **unified** (โซน A) | `run_monthly_unified.ps1` | วันที่ 1 ของเดือน 03:00 | scan APPROVED → merge **ทุก source** → `non_sap_target` + ปิดบริษัท + snapshot `NON_SAP_<yyyyMM>` |
| **retention** | `run_daily_retention.ps1` | ทุกวัน 04:00 | ล้าง append-only tables ให้เหลือ 1 ปี (`scan_load_log` + `approval_log`) |

> escalation รันทุกวันได้ปลอดภัย เพราะ job เช็กเองว่าใกล้วันที่ 1 หรือยัง (`ESCALATE_LEAD_DAYS`).
> escalate = **เพิ่ม admin เป็นผู้กด owner ยังกดได้** — ใครกดก่อนได้ก่อน. บันทึก role + กดแทนใครใน `approval_log`.
> งาน cancel (cancel_unified) เป็น on-demand ที่ admin สั่งเอง
>
> **เลิกใช้แล้ว:** task `ApprovalScanLoadMonthly` (เดิม `run_monthly_scan.ps1` → `scan_load.py` →
> `hr_position_target`) ถูกถอดออก — **HR_POSITION ไหลผ่าน scan_unified เข้า `non_sap_target`**
> เหมือน source อื่นแล้ว (มี 1 ตารางรวม ไม่แยก HR). `register_tasks.ps1` ยังถอน task ชื่อนี้ออกให้
> ถ้าเคยติดตั้งไว้ (กัน orphan). `run_monthly_scan.ps1` / `scan_load.py` ยังเก็บเป็น legacy (รันมือได้ ไม่ schedule)
>
> ปรับเวลา/วันของ unified ด้วย `-UnifiedTime` / `-UnifiedDay` ตอน register

---

## โครงไฟล์

```
scheduler/
├─ run_daily_expire.ps1    ← wrapper รัน expire_and_resend.py + log
├─ run_daily_escalate.ps1  ← wrapper รัน escalate_to_admin.py (ส่งให้ admin ใกล้วันที่ 1) + log
├─ run_monthly_unified.ps1 ← wrapper รัน scan_unified.py (scan APPROVED → merge → closures → snapshot) + log
├─ run_daily_retention.ps1 ← wrapper รัน retention_purge.py (ล้าง log เก่า) + log
├─ run_monthly_scan.ps1    ← [legacy] wrapper scan_load.py + snapshot.py (HR flow เดิม) — ไม่ schedule แล้ว
├─ register_tasks.ps1      ← ลงทะเบียน/ถอน task ใน Windows Task Scheduler (4 งาน + ถอน legacy scan)
├─ README.md               ← ไฟล์นี้
└─ logs/                   ← log แต่ละรอบ (สร้างอัตโนมัติ)
```

### run_monthly_unified.ps1 — เรียก `scan_unified.py` ซึ่งทำครบในตัว
1. scan `approval_status` หา APPROVED ของ cycle (ยังไม่ LOADED)
2. merge แต่ละ source เข้า `non_sap_target` + mark `load_status` + log + freshness
3. `run_closures` — ปิดบริษัทที่ถึงรอบปิด
4. `snapshot_unified` → `NON_SAP_<yyyyMM>` (ทำต่อ "เฉพาะเมื่อ merge/closure ไม่มี fail")

flag: `-DryRun` (ไม่เขียน/ไม่ mark/ไม่ snapshot), `-NoSnapshot`. ไม่ส่ง `--force`/`--overwrite`
ให้ snapshot เด็ดขาด. exit 1 = มี merge/closure ที่ fail (เตือน + ไม่ snapshot รอบนั้น)

wrapper ทุกตัว:
- หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ `cd`)
- เลือก Python จาก `.venv\Scripts\python.exe` ก่อน ถ้าไม่มีใช้ `py`
- เขียน log รวม stdout+stderr ลง `logs\` พร้อม timestamp + exit code

---

## วิธีใช้

### 1. ทดสอบ wrapper ก่อน (ปลอดภัย ไม่ยิง PA / ไม่เขียน target)
```powershell
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_escalate.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -DryRun
```
ดูผลใน `scheduler\logs\`

### 2. ลงทะเบียน task (ต้องเปิด PowerShell แบบ Administrator)
```powershell
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1
```
ปรับเวลาได้:
```powershell
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 `
    -ExpireTime 07:30 -UnifiedTime 03:30 -UnifiedDay 1
```

### 3. ตรวจว่าลงแล้ว
```powershell
Get-ScheduledTask -TaskName ApprovalExpireResendDaily, ApprovalEscalateAdminDaily, ApprovalUnifiedMonthly, ApprovalRetentionDaily
```
หรือเปิด **Task Scheduler** (taskschd.msc) → Task Scheduler Library

### 4. สั่งรันทันที (ทดสอบว่า task ทำงาน)
```powershell
Start-ScheduledTask -TaskName ApprovalExpireResendDaily
```

### 5. ถอน task
```powershell
powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 -Unregister
```

---

## รันมือ (ไม่ผ่าน scheduler)

```powershell
# expire + resend เดี๋ยวนี้ (ยิง PA จริง)
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1

# escalate ให้ admin เดี๋ยวนี้ (ทำเฉพาะถ้าใกล้วันที่ 1; รันมือทดสอบใช้ --force ตรงที่ py)
powershell -ExecutionPolicy Bypass -File scheduler\run_daily_escalate.ps1 -DryRun

# unified เดือนปัจจุบัน / เดือนที่ระบุ (scan APPROVED → merge ทุก source + ปิด + snapshot)
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -Cycle 2027-01
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -DryRun

# [legacy] HR flow เดิม (scan_load → hr_position_target) — ไม่ schedule แล้ว แต่รันมือได้
powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_scan.ps1 -Cycle 2027-01
```

---

## ข้อควรรู้ / production

- **ตัวตนที่รัน task**: ลงทะเบียนด้วย user ปัจจุบัน (`RunLevel Limited`). user นั้นต้อง
  - เข้าถึง `.env` (connection + `POWER_AUTOMATE_FLOW_URL`)
  - network ออกไป Azure SQL + Power Automate ได้ (firewall IP + proxy/SSL cert)
- บน **VM จริง** ควรตั้งให้ run "whether user is logged on or not" + ใส่ service account
  (แก้ `register_tasks.ps1` เพิ่ม `-LogonType Password`/`-RunLevel Highest` ตามนโยบาย)
- `expire` ยิง PA ผ่าน `pa_client.py` ที่ใช้ `truststore` (Windows cert store) — VM ต้องมี
  root CA ของ proxy ติดตั้งใน cert store เช่นกัน
- log เก็บไม่จำกัด — production ควรเพิ่ม log rotation / ล้างไฟล์เก่า
