<#
.SYNOPSIS
  Wrapper รายเดือน (unified) — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/scan_unified.py ซึ่งทำครบในตัว:
    1) scan approval_status หา APPROVED ของ cycle (ยังไม่ LOADED)
    2) merge แต่ละ source เข้า dbo.non_sap_target (กันปนด้วย source_key) + log + freshness
    3) run_closures (ปิดบริษัทที่ถึงรอบปิด)
    4) snapshot_unified -> NON_SAP_<yyyyMM>  (ทำต่อเฉพาะเมื่อ merge/closure ไม่มี fail)
  - default cycle = เดือนก่อนหน้า (YYYY-MM) เพราะการ์ดวันที่ 25 มี cycle เป็นเดือนที่ส่ง และงานนี้รันวันที่ 1 ของเดือนถัดไป
  - หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ cd)
  - log รวม stdout+stderr ลง scheduler/logs, เก็บ exit code จริง (1 = มี merge/closure fail)

.PARAMETER Cycle       override cycle_id (เช่น 2027-01) — เว้นว่าง = เดือนก่อนหน้า
.PARAMETER DryRun      ส่ง --dry-run (ไม่เขียน target / ไม่ mark / ไม่ snapshot) — ทดสอบ
.PARAMETER NoSnapshot  ข้ามขั้น snapshot

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_unified.ps1 -Cycle 2027-01 -DryRun
#>
[CmdletBinding()]
param(
    [string]$Cycle = "",
    [switch]$DryRun,
    [switch]$NoSnapshot
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\scan_unified.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) { Write-Error "ไม่พบสคริปต์: $Script"; exit 1 }
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

# cycle ของการ์ดคือเดือนที่ส่ง (วันที่ 25) งานนี้รันวันที่ 1 ของเดือนถัดไป จึงต้องใช้ "เดือนก่อนหน้า"
if ($Cycle -eq "") { $Cycle = (Get-Date -Day 1).AddMonths(-1).ToString("yyyy-MM") }
if ($Cycle -notmatch '^\d{4}-(0[1-9]|1[0-2])$') {
    Write-Error "cycle ต้องเป็นรูปแบบ YYYY-MM เดือน 01-12 (ได้: $Cycle)"
    exit 1
}

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) { $PyExe = $VenvPy } else { $PyExe = "py" }

$PyArgs = @($Script, "--cycle", $Cycle)
if ($DryRun)     { $PyArgs += "--dry-run" }
if ($NoSnapshot) { $PyArgs += "--no-snapshot" }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("unified_scan_{0}_{1}.log" -f $Cycle, $Stamp)

"=== scan_unified start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"cycle : $Cycle"                | Out-File -FilePath $LogFile -Append -Encoding utf8
"python: $PyExe"                | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')"  | Out-File -FilePath $LogFile -Append -Encoding utf8
"root  : $ProjectRoot"          | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                        | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== scan_unified exit $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

switch ($ExitCode) {
    0 { Write-Host "scan_unified (cycle $Cycle) OK. log: $LogFile" }
    2 { Write-Warning "scan_unified (cycle $Cycle) merge สำเร็จ แต่ snapshot รายเดือนถูก BLOCKED (ข้อมูลยังไม่ครบ) — ดูบริษัทที่ขาดใน log แล้วตามงานหรือรัน snapshot_unified.py --force. log: $LogFile" }
    default { Write-Warning "scan_unified (cycle $Cycle) มี merge/closure/snapshot ที่ fail (exit $ExitCode) — ตรวจ log + scan_load_log. log: $LogFile" }
}

exit $ExitCode
