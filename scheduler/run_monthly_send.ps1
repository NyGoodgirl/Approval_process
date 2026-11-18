<#
.SYNOPSIS
  Wrapper รายเดือน: ส่งการ์ดใบแรกของรอบ (วันที่ 25) — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/send_monthly.py (ยิง Power Automate จริง) แล้ว log ผลลง scheduler/logs
  รอบ (cycle) = เดือนปัจจุบันตามเวลาไทย เช่น รันวันที่ 2026-11-25 -> รอบ 2026-11
  exit code: 0 ปกติ, 1 มีบางบริษัทส่งไม่สำเร็จ (ดู log), 2 ล้มเหลว

.PARAMETER DryRun
  ส่ง --dry-run (แสดงแผน ไม่ส่งการ์ด)

.PARAMETER Cycle
  บังคับรอบ เช่น 2026-11 (เว้นว่าง = เดือนปัจจุบัน)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_send.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [string]$Cycle = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\send_monthly.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) { Write-Error "ไม่พบสคริปต์: $Script"; exit 1 }
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) { $PyExe = $VenvPy } else { $PyExe = "py" }
$PyArgs = @($Script)
if ($DryRun)       { $PyArgs += "--dry-run" }
if ($Cycle -ne "") { $PyArgs += @("--cycle", $Cycle) }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("send_monthly_{0}.log" -f $Stamp)

"=== send_monthly start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"------" | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "send_monthly เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
