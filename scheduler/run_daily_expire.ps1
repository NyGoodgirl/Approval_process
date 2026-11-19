<#
.SYNOPSIS
  Wrapper รายวันสำหรับ Flow 4 (expire + resend) — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/expire_and_resend.py (ยิง Power Automate จริง) แล้ว log ผลลง scheduler/logs
  - หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ cd)
  - เลือก Python: .venv ก่อน ถ้าไม่มีใช้ 'py' launcher
  - เก็บ exit code ของ Python เป็น exit code ของสคริปต์ (ให้ Task Scheduler เห็นผลจริง)

.PARAMETER DryRun
  ส่ง --dry-run (ไม่ยิง PA) — ใช้ทดสอบ wrapper อย่างปลอดภัย

.PARAMETER SourceKey
  จำกัดเฉพาะ source_key (ส่งต่อให้ --source-key) — เว้นว่าง = ทุก source

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1
  powershell -ExecutionPolicy Bypass -File scheduler\run_daily_expire.ps1 -DryRun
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
$Script      = Join-Path $ProjectRoot "src\expire_and_resend.py"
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

if ($DryRun)              { $PyArgs += "--dry-run" }
if ($SourceKey -ne "")    { $PyArgs += @("--source-key", $SourceKey) }

# --- log file ต่อวัน -----------------------------------------------------------
$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("expire_{0}.log" -f $Stamp)

"=== expire_and_resend start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"python: $PyExe"            | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"root  : $ProjectRoot"      | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                    | Out-File -FilePath $LogFile -Append -Encoding utf8

# รัน Python — รวม stdout+stderr เข้า log (UTF-8), เก็บ exit code
& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

if ($ExitCode -eq 0) {
    Write-Host "expire_and_resend เสร็จ (exit 0). log: $LogFile"
} else {
    Write-Warning ("expire_and_resend: มีการ์ดที่ส่งใหม่ไม่สำเร็จ (exit $ExitCode) การ์ดค้าง EXPIRED และจะไม่ถูกส่งใหม่อัตโนมัติ " +
                   "— ดูบรรทัด 'ERROR resend' ใน log แก้สาเหตุแล้วรันคำสั่ง resubmit_card ที่พิมพ์ไว้. log: $LogFile")
}
exit $ExitCode
