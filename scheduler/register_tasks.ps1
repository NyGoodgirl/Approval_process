<#
.SYNOPSIS
  ลงทะเบียน (หรือถอน) Windows Scheduled Tasks ของระบบ approval (4 งาน + snapshot retention แบบเลือกเปิด)

.DESCRIPTION
  สร้าง 4 task หลัก (และ ApprovalSnapshotRetentionMonthly เฉพาะเมื่อใส่ -EnableSnapshotRetention):
    0) ApprovalSyncConfigDaily    — sync SharePoint List → routing_rule   ทุกวัน 05:30
    0a2) ApprovalCloseCycleMonthly — ปิดรอบ ลบ item ค้างใน SharePoint list   วันที่ 1 06:00
    0a) ApprovalPollResults       — อ่านผลอนุมัติจาก SharePoint List "ApprovalLog" → DB   ทุก 30 นาที
    0b) ApprovalSendMonthly       — send_monthly ส่งการ์ดใบแรกของรอบ     วันที่ 25 06:30
    1) ApprovalExpireResendDaily  — รัน run_daily_expire.ps1     ทุกวัน 06:00
    2) ApprovalUnifiedMonthly     — รัน run_monthly_unified.ps1  วันที่ 1 ของเดือน 03:00
       (scan APPROVED → merge ทุก source เข้า non_sap_target → ปิดบริษัท → snapshot)
    3) ApprovalSnapshotRetentionMonthly — รัน run_monthly_snapshot_retention.ps1  วันที่ 1 04:30   [ปิดไว้เป็นค่าเริ่มต้น]
       (DROP ตาราง NON_SAP_<yyyyMM> / SAP_<yyyyMM> ที่ครบ 1 ปี — กู้คืนไม่ได้ จึงต้องใส่ -EnableSnapshotRetention)
       ถ้ามี task ApprovalRetentionDaily เดิมค้างอยู่ จะถอนออกให้ (retention ตัวเดิมถูกเลิกใช้แล้ว)
  idempotent: ถ้ามี task ชื่อเดิมอยู่ -> ถอนก่อนแล้วสร้างใหม่
  path ทั้งหมด resolve จากตำแหน่งสคริปต์ (ไม่พึ่ง cwd)

  หมายเหตุ: task ApprovalEscalateAdminDaily เลิกใช้แล้ว (การ์ดทุกใบส่งถึง owner และ admin พร้อมกันอยู่แล้ว
  และ escalate ทำให้การ์ดของ owner ใช้ไม่ได้) สคริปต์นี้ถอน task ชื่อนั้นออกให้ ไม่ลงทะเบียนใหม่.
  task เดิม ApprovalScanLoadMonthly (scan_load.py -> hr_position_target) ถูกเลิกใช้แล้ว
  — ทุก source ไหลผ่าน scan_unified. สคริปต์นี้ยังถอน
  task ชื่อนั้นออกให้ (กัน orphan จากการติดตั้งเดิม) แต่ไม่ลงทะเบียนใหม่.

  ⚠️ ต้องรัน PowerShell แบบ Administrator (Register-ScheduledTask ต้องสิทธิ์ admin)

.PARAMETER Unregister
  ถอน task ทั้งหมดออก (ไม่สร้างใหม่)
.PARAMETER EnableSnapshotRetention
  ลงทะเบียน ApprovalSnapshotRetentionMonthly (ค่าเริ่มต้น: ไม่ลงทะเบียน เพราะลบตารางจริง
  ควรลอง run_monthly_snapshot_retention.ps1 -DryRun ก่อน)
.PARAMETER ExpireTime
  เวลารัน expire รายวัน (default 06:00)

.PARAMETER UnifiedTime
  เวลารัน unified วันที่ UnifiedDay (default 03:00)

.PARAMETER UnifiedDay
  วันที่ของเดือนที่รัน unified (default 1)

.PARAMETER SnapshotRetentionTime
  เวลารัน snapshot retention วันที่ 1 (default 04:30 — หลัง unified)

.EXAMPLE
  # ลงทะเบียน (รันใน PowerShell admin)
  powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1

  # ถอน
  powershell -ExecutionPolicy Bypass -File scheduler\register_tasks.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [switch]$Unregister,
    [string]$CloseCycleTime = "06:00", # ปิดรอบ: ลบ item ที่ค้างใน SharePoint list (วันที่ 1)
    [int]$PollMinutes = 30,            # ความถี่อ่านผลอนุมัติจาก SharePoint (นาที)
    [string]$SyncConfigTime = "05:30", # sync approver config จาก SharePoint (ก่อน expire/resend)
    [string]$SendTime    = "06:30",   # ส่งการ์ดใบแรกของรอบ (หลัง sync 05:30)
    [int]$SendDay        = 25,        # วันที่ของเดือนที่ส่งการ์ดใบแรก (รอบ = เดือนนั้น)
    [string]$ExpireTime  = "06:00",
    [string]$UnifiedTime = "03:00",   # scan_unified: scan APPROVED → merge → closures → snapshot
    [int]$UnifiedDay     = 1,         # วันที่ของเดือนที่รัน unified (default วันที่ 1)
    [switch]$EnableSnapshotRetention, # ลงทะเบียน ApprovalSnapshotRetentionMonthly (ลบ NON_SAP_/SAP_<yyyyMM> ที่ครบ 1 ปี)
    [string]$SnapshotRetentionTime = "04:30"  # วันที่ 1 ของเดือน (หลัง unified 03:00)
)

$ErrorActionPreference = "Stop"

$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Path
$SyncConfigWrap = Join-Path $ScriptDir "run_daily_sync_config.ps1"
$PollWrap      = Join-Path $ScriptDir "run_poll_approvals.ps1"
$CloseWrap     = Join-Path $ScriptDir "run_close_cycle.ps1"
$SendWrap      = Join-Path $ScriptDir "run_monthly_send.ps1"
$ExpireWrap    = Join-Path $ScriptDir "run_daily_expire.ps1"
$UnifiedWrap   = Join-Path $ScriptDir "run_monthly_unified.ps1"

$TaskSyncConfig = "ApprovalSyncConfigDaily"
$TaskPoll      = "ApprovalPollResults"
$TaskClose     = "ApprovalCloseCycleMonthly"
$TaskSend      = "ApprovalSendMonthly"
$TaskExpire    = "ApprovalExpireResendDaily"
$TaskEscalate  = "ApprovalEscalateAdminDaily"   # legacy — ถอนออกเท่านั้น ไม่ลงทะเบียนใหม่
$TaskScan      = "ApprovalScanLoadMonthly"   # legacy — ถอนออกเท่านั้น ไม่ลงทะเบียนใหม่
$TaskUnified   = "ApprovalUnifiedMonthly"
$TaskRetention = "ApprovalRetentionDaily"   # legacy — ถอนออกเท่านั้น ไม่ลงทะเบียนใหม่
$TaskSnapRetention = "ApprovalSnapshotRetentionMonthly"
$SnapRetentionWrap = Join-Path $ScriptDir "run_monthly_snapshot_retention.ps1"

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
    Remove-TaskIfExists $TaskPoll
    Remove-TaskIfExists $TaskClose
    Remove-TaskIfExists $TaskSend
    Remove-TaskIfExists $TaskExpire
    Remove-TaskIfExists $TaskEscalate
    Remove-TaskIfExists $TaskScan
    Remove-TaskIfExists $TaskUnified
    Remove-TaskIfExists $TaskRetention
    Remove-TaskIfExists $TaskSnapRetention
    Write-Host "ถอน task ทั้งหมดเรียบร้อย"
    exit 0
}

if (-not (Test-Path $SyncConfigWrap)) { Write-Error "ไม่พบ $SyncConfigWrap"; exit 1 }
if (-not (Test-Path $PollWrap))      { Write-Error "ไม่พบ $PollWrap";      exit 1 }
if (-not (Test-Path $CloseWrap))     { Write-Error "ไม่พบ $CloseWrap";     exit 1 }
if (-not (Test-Path $SendWrap))      { Write-Error "ไม่พบ $SendWrap";      exit 1 }
if (-not (Test-Path $ExpireWrap))    { Write-Error "ไม่พบ $ExpireWrap";    exit 1 }
if (-not (Test-Path $UnifiedWrap))   { Write-Error "ไม่พบ $UnifiedWrap";   exit 1 }

# legacy: ถ้ามี task scan / escalate เดิมค้างอยู่ ถอนออก (ไม่ลงทะเบียนใหม่)
Remove-TaskIfExists $TaskScan
Remove-TaskIfExists $TaskEscalate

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

# --- 0a) อ่านผลอนุมัติจาก SharePoint List ทุก $PollMinutes นาที (Power Automate เขียนผลลง List แทนการยิง callback) ---
Remove-TaskIfExists $TaskPoll
$ActionPoll = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $PollWrap)
$TriggerPoll = New-ScheduledTaskTrigger -Once -At (Get-Date).Date `
    -RepetitionInterval (New-TimeSpan -Minutes $PollMinutes)
$SettingsPoll = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $TaskPoll -Action $ActionPoll `
    -Trigger $TriggerPoll -Settings $SettingsPoll -User $User -RunLevel Limited `
    -Description "อ่านผลอนุมัติ (Approve/Reject) จาก SharePoint List แล้วบันทึกลง approval_status ทุก $PollMinutes นาที" | Out-Null
Write-Host "ลงทะเบียน: $TaskPoll (ทุก $PollMinutes นาที)"
# --- 0a2) ปิดรอบวันที่ 1 ($CloseCycleTime): อ่านผลรอบสุดท้าย + ลบ item ที่ค้างของเดือนก่อน ---
Remove-TaskIfExists $TaskClose
$ActionClose = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $CloseWrap)
$CimTriggerClose = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler `
    -ClassName MSFT_TaskMonthlyTrigger
$CloseTrigger = New-CimInstance -CimClass $CimTriggerClose -ClientOnly
$CloseTrigger.DaysOfMonth   = 1
$CloseTrigger.MonthsOfYear  = 4095   # ทุกเดือน
$CloseTrigger.StartBoundary = ([DateTime]::Today.ToString("yyyy-MM-dd") + "T" + $CloseCycleTime + ":00")
$CloseTrigger.Enabled = $true
$SettingsClose = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskClose -Action $ActionClose `
    -Trigger $CloseTrigger -Settings $SettingsClose -User $User -RunLevel Limited `
    -Description "ปิดรอบ: ลบ item ที่ค้างใน SharePoint list ApprovalLog ของเดือนก่อน วันที่ 1" | Out-Null
Write-Host "ลงทะเบียน: $TaskClose (วันที่ 1 ของเดือน $CloseCycleTime)"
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

# legacy: ถอน ApprovalRetentionDaily เดิมที่อาจค้างอยู่ (ไม่ลงทะเบียนใหม่)
Remove-TaskIfExists $TaskRetention

# --- 3) monthly snapshot retention (DROP NON_SAP_/SAP_<yyyyMM> ที่ครบ 1 ปี) วันที่ 1 ---
# ปิดไว้เป็นค่าเริ่มต้น เพราะ DROP TABLE กู้คืนไม่ได้ ลงทะเบียนเมื่อใส่ -EnableSnapshotRetention
Remove-TaskIfExists $TaskSnapRetention
if ($EnableSnapshotRetention) {
    if (-not (Test-Path $SnapRetentionWrap)) { Write-Error "ไม่พบ $SnapRetentionWrap"; exit 1 }
    $ActionSnapRet = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $SnapRetentionWrap)
    $CimTriggerSnapRet = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler `
        -ClassName MSFT_TaskMonthlyTrigger
    $SnapRetTrigger = New-CimInstance -CimClass $CimTriggerSnapRet -ClientOnly
    $SnapRetTrigger.DaysOfMonth   = 1
    $SnapRetTrigger.MonthsOfYear  = 4095
    $SnapRetTrigger.StartBoundary = ([DateTime]::Today.ToString("yyyy-MM-dd") + "T" + $SnapshotRetentionTime + ":00")
    $SnapRetTrigger.Enabled = $true
    $SettingsSnapRet = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Hours 1)
    Register-ScheduledTask -TaskName $TaskSnapRetention -Action $ActionSnapRet `
        -Trigger $SnapRetTrigger -Settings $SettingsSnapRet -User $User -RunLevel Limited `
        -Description "Retention: ลบตาราง snapshot NON_SAP_<yyyyMM> / SAP_<yyyyMM> ที่ครบ 1 ปี วันที่ 1" | Out-Null
    Write-Host "ลงทะเบียน: $TaskSnapRetention (วันที่ 1 ของเดือน $SnapshotRetentionTime)"
} else {
    Write-Host "ข้าม: $TaskSnapRetention (ใส่ -EnableSnapshotRetention เมื่อพร้อมเปิดใช้)"
}
Write-Host ""
$Registered = @($TaskPoll, $TaskClose, $TaskSyncConfig, $TaskSend, $TaskExpire, $TaskUnified)
if ($EnableSnapshotRetention) { $Registered += $TaskSnapRetention }
Write-Host ("เสร็จ. ตรวจได้ด้วย: Get-ScheduledTask -TaskName " + ($Registered -join ","))
Write-Host "ดู log ที่: $ScriptDir\logs"
