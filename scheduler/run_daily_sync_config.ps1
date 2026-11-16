<#
.SYNOPSIS
  Wrapper รายวันสำหรับ sync approver config (SharePoint List -> routing_rule)

.DESCRIPTION
  รัน src/sync_routing_from_sharepoint.py แล้ว log ผลลง scheduler/logs
  ต้องรันก่อน task ที่ส่งการ์ด (expire/resend 06:00) เพื่อให้ owner/admin ใหม่มีผลในรอบนั้น
  exit code: 0 ปกติ, 1 มีแถวใน List ถูกปฏิเสธ (ดู SyncMessage ใน List), 2 ล้มเหลว

.PARAMETER DryRun
  ส่ง --dry-run (แสดงแผน ไม่เขียน DB/List)

.PARAMETER DeactivateMissing
  ส่ง --deactivate-missing (ปิด rule ที่ไม่อยู่ใน List แล้ว)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_sync_config.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$DeactivateMissing
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\sync_routing_from_sharepoint.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) { Write-Error "ไม่พบสคริปต์: $Script"; exit 1 }
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) { $PyExe = $VenvPy } else { $PyExe = "py" }
$PyArgs = @($Script)
if ($DryRun)            { $PyArgs += "--dry-run" }
if ($DeactivateMissing) { $PyArgs += "--deactivate-missing" }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("sync_config_{0}.log" -f $Stamp)

"=== sync_routing_from_sharepoint start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"------" | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "sync config เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
