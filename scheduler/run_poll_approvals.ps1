<#
.SYNOPSIS
  Wrapper อ่านผลอนุมัติจาก SharePoint List "ApprovalLog" แล้วบันทึกลง DB (ทุก 30 นาที)
.DESCRIPTION
  รัน src/callback_app.py: บันทึกผลลง DB, ส่งอีเมล [Recorded]/[Not Recorded], ลบ item ที่ประมวลผลแล้ว
  ต่อท้ายไฟล์ log รายวัน scheduler/logs/poll_approvals_<yyyy-MM-dd>.log
  exit code: 0 ปกติ, 1 มีแถวที่บันทึกไม่ได้รอบนี้ (ลองใหม่รอบหน้า), 2 อ่าน List ไม่ได้
.PARAMETER DryRun
  ส่ง --dry-run (แสดงรายการที่รอ ไม่เขียน DB/List ไม่ส่งอีเมล)
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_poll_approvals.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\callback_app.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) { Write-Error "ไม่พบสคริปต์: $Script"; exit 1 }
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) { $PyExe = $VenvPy } else { $PyExe = "py" }
$PyArgs = @($Script)
if ($DryRun)            { $PyArgs += "--dry-run" }

$Stamp   = Get-Date -Format "yyyy-MM-dd"
$LogFile = Join-Path $LogDir ("poll_approvals_{0}.log" -f $Stamp)

"=== callback_app start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"------" | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "poll approvals เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
