<#
.SYNOPSIS
  Wrapper รายวันสำหรับ escalation — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/escalate_to_admin.py (ยิง Power Automate จริง) แล้ว log ผลลง scheduler/logs
  job จะ escalate เฉพาะเมื่อ "ใกล้วันที่ 1" (ภายใน ESCALATE_LEAD_DAYS วัน) เท่านั้น —
  รันทุกวันได้ปลอดภัย วันที่ไม่เข้าหน้าต่างจะไม่ทำอะไร (in_window=false).
  - หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ cd)
  - เลือก Python: .venv ก่อน ถ้าไม่มีใช้ 'py' launcher
  - เก็บ exit code ของ Python เป็น exit code ของสคริปต์

.PARAMETER DryRun
  ส่ง --dry-run (ไม่ยิง PA) — ใช้ทดสอบ wrapper อย่างปลอดภัย

.PARAMETER SourceKey
  จำกัดเฉพาะ source_key (ส่งต่อให้ --source-key) — เว้นว่าง = ทุก source

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_escalate.ps1
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_escalate.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [string]$SourceKey = ""
)

$ErrorActionPreference = "Stop"

# --- resolve paths (จากตำแหน่งสคริปต์ ไม่พึ่ง cwd) ---------------------------
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\escalate_to_admin.py"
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

if ($DryRun)           { $PyArgs += "--dry-run" }
if ($SourceKey -ne "") { $PyArgs += @("--source-key", $SourceKey) }

# --- log file ต่อวัน -----------------------------------------------------------
$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("escalate_{0}.log" -f $Stamp)

"=== escalate_to_admin start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"python: $PyExe"               | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"root  : $ProjectRoot"         | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                       | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "escalate_to_admin เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
