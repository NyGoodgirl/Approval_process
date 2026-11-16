<#
.SYNOPSIS
  Wrapper วันที่ 1 ของเดือนสำหรับ scan/load — เรียกโดย Windows Task Scheduler

.DESCRIPTION
  รัน src/scan_load.py โหลด APPROVED เข้า target สำหรับ cycle ที่กำหนด
  - default cycle = เดือนปัจจุบัน (YYYY-MM) ของวันที่รัน (วันที่ 1 = โหลดของเดือนนั้น)
  - หา project root จากตำแหน่งไฟล์เอง (ไม่ใช้ cd)
  - log ผลลง scheduler/logs, เก็บ exit code จริง

.PARAMETER Cycle
  override cycle_id (เช่น 2027-01) — เว้นว่าง = เดือนปัจจุบัน

.PARAMETER DryRun
  ส่ง --dry-run (ไม่เขียน target) — ใช้ทดสอบ

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_scan.ps1
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_scan.ps1 -Cycle 2027-01 -DryRun
#>
[CmdletBinding()]
param(
    [string]$Cycle = "",
    [switch]$DryRun,
    [switch]$NoSnapshot   # ข้ามขั้น snapshot (default = ทำ snapshot ต่อหลัง scan)
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\scan_load.py"
$SnapScript  = Join-Path $ProjectRoot "src\snapshot.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) {
    Write-Error "ไม่พบสคริปต์: $Script"
    exit 1
}
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

# cycle: default = เดือนปัจจุบัน
if ($Cycle -eq "") {
    $Cycle = Get-Date -Format "yyyy-MM"
}
if ($Cycle -notmatch '^\d{4}-\d{2}$') {
    Write-Error "cycle ต้องเป็นรูปแบบ YYYY-MM (ได้: $Cycle)"
    exit 1
}

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) {
    $PyExe  = $VenvPy
} else {
    $PyExe  = "py"
}
$PyArgs = @($Script, "--cycle", $Cycle)
if ($DryRun) { $PyArgs += "--dry-run" }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("scan_{0}_{1}.log" -f $Cycle, $Stamp)

"=== scan_load start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"cycle : $Cycle"            | Out-File -FilePath $LogFile -Append -Encoding utf8
"python: $PyExe"            | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"root  : $ProjectRoot"      | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                    | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "scan_load (cycle $Cycle) เสร็จ (exit $ExitCode). log: $LogFile"

# ---- snapshot ต่อ (เฉพาะเมื่อ scan สำเร็จ, ไม่ใช่ dry-run, ไม่ปิดด้วย -NoSnapshot) ----
# หมายเหตุ: scheduler ไม่ส่ง --force / --overwrite เด็ดขาด (ต้องเป็นการตัดสินใจของคน)
#   snapshot exit: 0=สำเร็จ/SKIPPED · 2=BLOCKED (แจ้งคนตามงาน) · 1=FAILED (สืบปัญหาระบบ)
if ($ExitCode -eq 0 -and -not $DryRun -and -not $NoSnapshot) {
    $SnapLog = Join-Path $LogDir ("snapshot_{0}_{1}.log" -f $Cycle, $Stamp)
    "=== snapshot start $(Get-Date -Format o) (cycle $Cycle) ===" | Out-File -FilePath $SnapLog -Encoding utf8
    & $PyExe $SnapScript --cycle $Cycle *>&1 | Out-File -FilePath $SnapLog -Append -Encoding utf8
    $SnapExit = $LASTEXITCODE
    "=== snapshot exit $SnapExit @ $(Get-Date -Format o) ===" | Out-File -FilePath $SnapLog -Append -Encoding utf8
    switch ($SnapExit) {
        0 { Write-Host "snapshot (cycle $Cycle) OK/SKIPPED. log: $SnapLog" }
        2 { Write-Warning "snapshot (cycle $Cycle) BLOCKED — ข้อมูลยังไม่ครบ ต้องตามงาน แล้วรัน run\snapshot.ps1 -Force เมื่อยืนยัน. log: $SnapLog" }
        default { Write-Error "snapshot (cycle $Cycle) FAILED (exit $SnapExit) — สืบปัญหาระบบ. log: $SnapLog" }
    }
}
elseif ($DryRun) {
    Write-Host "(dry-run: ข้าม snapshot)"
}

exit $ExitCode
