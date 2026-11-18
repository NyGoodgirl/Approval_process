<#
.SYNOPSIS
  ลงทะเบียน (หรือถอน) Windows Scheduled Tasks สองตัวสำหรับระบบ approval

.DESCRIPTION
  สร้าง 4 task:
    1) ApprovalExpireResendDaily  — รัน run_daily_expire.ps1     ทุกวัน 06:00
    1b) ApprovalEscalateAdminDaily — รัน run_daily_escalate.ps1  ทุกวัน 07:00
       (ส่งการ์ดให้ admin เมื่อ owner ยังไม่กดใกล้วันที่ 1; job self-gate ด้วย lead-days)
    2) ApprovalUnifiedMonthly     — รัน run_monthly_unified.ps1  วันที่ 1 ของเดือน 03:00
       (scan APPROVED → merge ทุก source เข้า non_sap_target → ปิดบริษัท → snapshot)
    3) ApprovalRetentionDaily     — รัน run_daily_retention.ps1  ทุกวัน 04:00
       (ล้าง append-only tables ให้เหลือ 1 ปี — scan_load_log + approval_log)
  idempotent: ถ้ามี task ชื่อเดิมอยู่ -> ถอนก่อนแล้วสร้างใหม่
  path ทั้งหมด resolve จากตำแหน่งสคริปต์ (ไม่พึ่ง cwd)

  หมายเหตุ: task เดิม ApprovalScanLoadMonthly (scan_load.py -> hr_position_target) ถูกเลิกใช้แล้ว
  — HR_POSITION ไหลผ่าน scan_unified เข้า non_sap_target เหมือน source อื่น. สคริปต์นี้ยังถอน
  task ชื่อนั้นออกให้ (กัน orphan จากการติดตั้งเดิม) แต่ไม่ลงทะเบียนใหม่.

  ⚠️ ต้องรัน PowerShell แบบ Administrator (Register-ScheduledTask ต้องสิทธิ์ admin)

.PARAMETER Unregister
  ถอน task ทั้งหมดออก (ไม่สร้างใหม่)

.PARAMETER ExpireTime
  เวลารัน expire รายวัน (default 06:00)

.PARAMETER UnifiedTime
  เวลารัน unified วันที่ UnifiedDay (default 03:00)

.PARAMETER UnifiedDay
  วันที่ของเดือนที่รัน unified (default 1)

.PARAMETER RetentionTime
  เวลารัน retention รายวัน (default 04:00 — หลัง unified)

.EXAMPLE
  # ลงทะเบียน (รันใน PowerShell admin)
  powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1

  # ถอน
  powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [switch]$Unregister,
    [string]$SyncConfigTime = "05:30", # sync approver config จาก SharePoint (ก่อน expire/resend)
    [string]$SendTime    = "06:30",   # ส่งการ์ดใบแรกของรอบ (หลัง sync 05:30)
    [int]$SendDay        = 25,        # วันที่ของเดือนที่ส่งการ์ดใบแรก (รอบ = เดือนนั้น)
    [string]$ExpireTime  = "06:00",
    [string]$EscalateTime = "07:00",  # escalation รายวัน (job self-gate: ทำงานเฉพาะใกล้วันที่ 1)
    [string]$UnifiedTime = "03:00",   # scan_unified: scan APPROVED → merge → closures → snapshot
    [int]$UnifiedDay     = 1,         # วันที่ของเดือนที่รัน unified (default วันที่ 1)
    [string]$RetentionTime = "04:00"  # retention รายวัน (หลัง unified)
)

$ErrorActionPreference = "Stop"

$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Path
$SyncConfigWrap = Join-Path $ScriptDir "run_daily_sync_config.ps1"
$SendWrap      = Join-Path $ScriptDir "run_monthly_send.ps1"
$ExpireWrap    = Join-Path $ScriptDir "run_daily_expire.ps1"
$EscalateWrap  = Join-Path $ScriptDir "run_daily_escalate.ps1"
$UnifiedWrap   = Join-Path $ScriptDir "run_monthly_unified.ps1"
$RetentionWrap = Join-Path $ScriptDir "run_daily_retention.ps1"

$TaskSyncConfig = "ApprovalSyncConfigDaily"
$TaskSend      = "ApprovalSendMonthly"
$TaskExpire    = "ApprovalExpireResendDaily"
$TaskEscalate  = "ApprovalEscalateAdminDaily"
$TaskScan      = "ApprovalScanLoadMonthly"   # legacy — ถอนออกเท่านั้น ไม่ลงทะเบียนใหม่
$TaskUnified   = "ApprovalUnifiedMonthly"
$TaskRetention = "ApprovalRetentionDaily"

function Remove-TaskIfExists([string]$Name) {
    $existing = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
        Write-Host "ถอน task เดิม: $Name"
    }
}

# --- ถอนอย่างเดียว ---
if ($Unregister) {
    Remove-TaskIfExists $TaskSyncConfig
    Remove-TaskIfExists $TaskSend
    Remove-TaskIfExists $TaskExpire
    Remove-TaskIfExists $TaskEscalate
    Remove-TaskIfExists $TaskScan
    Remove-TaskIfExists $TaskUnified
    Remove-TaskIfExists $TaskRetention
    Write-Host "ถอน task ทั้งหมดเรียบร้อย"
    exit 0
}

if (-not (Test-Path $SyncConfigWrap)) { Write-Error "ไม่พบ $SyncConfigWrap"; exit 1 }
if (-not (Test-Path $SendWrap))      { Write-Error "ไม่พบ $SendWrap";      exit 1 }
if (-not (Test-Path $ExpireWrap))    { Write-Error "ไม่พบ $ExpireWrap";    exit 1 }
if (-not (Test-Path $EscalateWrap))  { Write-Error "ไม่พบ $EscalateWrap";  exit 1 }
if (-not (Test-Path $UnifiedWrap))   { Write-Error "ไม่พบ $UnifiedWrap";   exit 1 }
if (-not (Test-Path $RetentionWrap)) { Write-Error "ไม่พบ $RetentionWrap"; exit 1 }

# legacy: ถ้ามี task scan เดิมค้างอยู่ ถอนออก (ไม่ลงทะเบียนใหม่) — HR ไหลผ่าน unified แล้ว
Remove-TaskIfExists $TaskScan

# รันในสิทธิ์ของผู้ใช้ปัจจุบัน (ต้องมี .env + network เข้าถึง Azure SQL/PA)
$User = "$env:USERDOMAIN\$env:USERNAME"

# --- 0) daily sync approver config (SharePoint List -> routing_rule) ก่อน expire/resend ---
Remove-TaskIfExists $TaskSyncConfig
$ActionSync = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $SyncConfigWrap)
$TriggerSync = New-ScheduledTaskTrigger -Daily -At $SyncConfigTime
$SettingsSync = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskSyncConfig -Action $ActionSync `
    -Trigger $TriggerSync -Settings $SettingsSync -User $User -RunLevel Limited `
    -Description "Sync owner/admin ของแต่ละบริษัทจาก SharePoint List เข้า routing_rule ทุกวัน (ก่อนรอบส่งการ์ด)" | Out-Null
Write-Host "ลงทะเบียน: $TaskSyncConfig (ทุกวัน $SyncConfigTime)"

# --- 0b) monthly first send (วันที่ $SendDay, รอบ = เดือนนั้น) ---
Remove-TaskIfExists $TaskSend
$ActionSend = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $SendWrap)
$CimTriggerSend = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler `
    -ClassName MSFT_TaskMonthlyTrigger
$SendTrigger = New-CimInstance -CimClass $CimTriggerSend -ClientOnly
$SendTrigger.DaysOfMonth   = $SendDay
$SendTrigger.MonthsOfYear  = 4095   # ทุกเดือน
$SendTrigger.StartBoundary = ([DateTime]::Today.ToString("yyyy-MM-dd") + "T" + $SendTime + ":00")
$SendTrigger.Enabled = $true
$SettingsSend = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName $TaskSend -Action $ActionSend `
    -Trigger $SendTrigger -Settings $SettingsSend -User $User -RunLevel Limited `
    -Description "ส่งการ์ดใบแรกของรอบเดือนให้ทุกบริษัทที่ active (ยิง Power Automate) วันที่ $SendDay" | Out-Null
Write-Host "ลงทะเบียน: $TaskSend (วันที่ $SendDay ของเดือน $SendTime)"

# --- 1) daily expire ---
Remove-TaskIfExists $TaskExpire
$ActionExpire = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $ExpireWrap)
$TriggerExpire = New-ScheduledTaskTrigger -Daily -At $ExpireTime
$SettingsExpire = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskExpire -Action $ActionExpire `
    -Trigger $TriggerExpire -Settings $SettingsExpire -User $User -RunLevel Limited `
    -Description "Flow 4: expire การ์ดหมดอายุ + resend (ยิง Power Automate) ทุกวัน" | Out-Null
Write-Host "ลงทะเบียน: $TaskExpire (ทุกวัน $ExpireTime)"

# --- 1b) daily escalate (ส่งให้ admin เมื่อใกล้วันที่ 1; job self-gate ด้วย lead-days) ---
Remove-TaskIfExists $TaskEscalate
$ActionEscalate = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $EscalateWrap)
$TriggerEscalate = New-ScheduledTaskTrigger -Daily -At $EscalateTime
$SettingsEscalate = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskEscalate -Action $ActionEscalate `
    -Trigger $TriggerEscalate -Settings $SettingsEscalate -User $User -RunLevel Limited `
    -Description "Escalation: ส่งการ์ดให้ admin เมื่อ owner ยังไม่กดใกล้วันที่ 1 (ยิง Power Automate) ทุกวัน" | Out-Null
Write-Host "ลงทะเบียน: $TaskEscalate (ทุกวัน $EscalateTime)"

# --- 2) monthly unified (scan APPROVED → merge → closures → snapshot) วันที่ $UnifiedDay ---
Remove-TaskIfExists $TaskUnified
$ActionUnified = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $UnifiedWrap)
$CimTriggerUnified = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler `
    -ClassName MSFT_TaskMonthlyTrigger
$UnifiedTrigger = New-CimInstance -CimClass $CimTriggerUnified -ClientOnly
$UnifiedTrigger.DaysOfMonth   = $UnifiedDay
$UnifiedTrigger.MonthsOfYear  = 4095   # ทุกเดือน (bitmask ม.ค.-ธ.ค. = 2^12-1)
$UnifiedTrigger.StartBoundary = ([DateTime]::Today.ToString("yyyy-MM-dd") + "T" + $UnifiedTime + ":00")
$UnifiedTrigger.Enabled = $true

$SettingsUnified = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 3)
Register-ScheduledTask -TaskName $TaskUnified -Action $ActionUnified `
    -Trigger $UnifiedTrigger -Settings $SettingsUnified -User $User -RunLevel Limited `
    -Description "Unified: scan APPROVED + merge ทุก source + ปิดบริษัท + snapshot NON_SAP_<yyyyMM> รายเดือน" | Out-Null
Write-Host "ลงทะเบียน: $TaskUnified (วันที่ $UnifiedDay ของเดือน $UnifiedTime)"

# --- 3) daily retention (ล้าง append-only tables ให้เหลือ 1 ปี) ---
Remove-TaskIfExists $TaskRetention
$ActionRetention = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $RetentionWrap)
$TriggerRetention = New-ScheduledTaskTrigger -Daily -At $RetentionTime
$SettingsRetention = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskRetention -Action $ActionRetention `
    -Trigger $TriggerRetention -Settings $SettingsRetention -User $User -RunLevel Limited `
    -Description "Retention: ล้าง scan_load_log + approval_log ให้เหลือ 1 ปี ทุกวัน" | Out-Null
Write-Host "ลงทะเบียน: $TaskRetention (ทุกวัน $RetentionTime)"

Write-Host ""
Write-Host "เสร็จ. ตรวจได้ด้วย: Get-ScheduledTask -TaskName $TaskExpire,$TaskEscalate,$TaskUnified,$TaskRetention"
Write-Host "ดู log ที่: $ScriptDir\logs"
