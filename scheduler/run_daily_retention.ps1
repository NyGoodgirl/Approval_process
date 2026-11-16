<#
.SYNOPSIS
  Wrapper รายวันสำหรับ retention — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/retention_purge.py (ล้าง append-only tables ให้เหลือ 1 ปี) แล้ว log ผลลง scheduler/logs
  - หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ cd)
  - เลือก Python: .venv ก่อน ถ้าไม่มีใช้ 'py' launcher
  - เก็บ exit code ของ Python เป็น exit code ของสคริปต์ (ให้ Task Scheduler เห็นผลจริง)

.PARAMETER DryRun
  ส่ง --dry-run (ไม่ลบจริง) — ใช้ทดสอบ wrapper อย่างปลอดภัย

.PARAMETER Days
  เก็บกี่วันล่าสุด (ส่งต่อให้ --days) — เว้นว่าง = default 365 ในสคริปต์ Python

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_retention.ps1
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_retention.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [int]$Days
)

$ErrorActionPreference = "Stop"

# --- resolve paths (จากตำแหน่งสคริปต์ ไม่พึ่ง cwd) ---------------------------
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\retention_purge.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) {
    Write-Error "ไม่พบสคริปต์: $Script"
    exit 1
}
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

# --- เลือก Python: .venv ก่อน ไม่งั้น 'py' --------------------------------------
$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) {
    $PyExe  = $VenvPy
    $PyArgs = @($Script)
} else {
    $PyExe  = "py"
    $PyArgs = @($Script)
}

if ($DryRun)                         { $PyArgs += "--dry-run" }
if ($PSBoundParameters.ContainsKey('Days')) { $PyArgs += @("--days", $Days) }

# --- log file ต่อวัน -----------------------------------------------------------
$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("retention_{0}.log" -f $Stamp)

"=== retention_purge start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"python: $PyExe"            | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"root  : $ProjectRoot"      | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                    | Out-File -FilePath $LogFile -Append -Encoding utf8

# รัน Python — รวม stdout+stderr เข้า log (UTF-8), เก็บ exit code
& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "retention_purge เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
