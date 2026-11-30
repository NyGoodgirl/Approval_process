<#
.SYNOPSIS
  Wrapper ปิดรอบรายเดือน: อ่านผลอนุมัติรอบสุดท้าย แล้วลบ item ที่ค้างใน SharePoint List "ApprovalLog" ของเดือนก่อน
.DESCRIPTION
  รัน src/callback_app.py --close-cycle <เดือนก่อนหน้า> วันที่ 1 เวลา 06:00
  ประมวลผลผลกดที่ค้างก่อน (ส่งอีเมล) แล้วลบ item ทั้งหมดของรอบนั้น และแจ้งผู้ดูแลถ้ามีผลกดที่บันทึกไม่ได้
  exit code: 0 ปกติ, 1 มีแถวบันทึกไม่ได้, 2 อ่าน List ไม่ได้ หรือ -Cycle ผิดรูปแบบ
.PARAMETER Cycle
  รอบที่จะปิด YYYY-MM (default = เดือนก่อนหน้า)
.PARAMETER DryRun
  ส่ง --dry-run (แสดงแผน ไม่เขียน DB/List ไม่ส่งอีเมล)
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_close_cycle.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [string]$Cycle = "",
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
if (-not $Cycle) { $Cycle = (Get-Date -Day 1).AddMonths(-1).ToString("yyyy-MM") }
if ($Cycle -notmatch '^\d{4}-(0[1-9]|1[0-2])$') { Write-Error "Cycle ต้องเป็น YYYY-MM"; exit 2 }
$PyArgs = @($Script, "--close-cycle", $Cycle)
if ($DryRun)            { $PyArgs += "--dry-run" }

$Stamp   = Get-Date -Format "yyyy-MM-dd"
$LogFile = Join-Path $LogDir ("close_cycle_{0}.log" -f $Stamp)

"=== close cycle start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"------" | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "close cycle เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
