<#
.SYNOPSIS
  Wrapper รายเดือนสำหรับลบตาราง snapshot NON_SAP_<yyyyMM> / SAP_<yyyyMM> ที่ครบ 1 ปี

.DESCRIPTION
  รัน src/retention_snapshot_tables.py แล้ว log ผลลง scheduler/logs
  เก็บ exit code ของ Python เป็น exit code ของสคริปต์

.PARAMETER DryRun
  ส่ง --dry-run (แสดงรายการที่จะลบ ไม่ลบจริง)

.PARAMETER Months
  เก็บกี่เดือน (ส่งต่อให้ --months) — เว้นว่าง = default 12

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scheduler\run_monthly_snapshot_retention.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [int]$Months
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$Script      = Join-Path $ProjectRoot "src\retention_snapshot_tables.py"
$LogDir      = Join-Path $ScriptDir "logs"

if (-not (Test-Path $Script)) {
    Write-Error "ไม่พบสคริปต์: $Script"
    exit 1
}
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPy) { $PyExe = $VenvPy } else { $PyExe = "py" }
$PyArgs = @($Script)

if ($DryRun)                                 { $PyArgs += "--dry-run" }
if ($PSBoundParameters.ContainsKey('Months')) { $PyArgs += @("--months", $Months) }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmmss"
$LogFile = Join-Path $LogDir ("retention_snapshot_{0}.log" -f $Stamp)

"=== retention_snapshot_tables start $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Encoding utf8
"python: $PyExe"               | Out-File -FilePath $LogFile -Append -Encoding utf8
"args  : $($PyArgs -join ' ')" | Out-File -FilePath $LogFile -Append -Encoding utf8
"------"                       | Out-File -FilePath $LogFile -Append -Encoding utf8

& $PyExe @PyArgs *>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

"------" | Out-File -FilePath $LogFile -Append -Encoding utf8
"=== exit code $ExitCode @ $(Get-Date -Format o) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

Write-Host "retention_snapshot_tables เสร็จ (exit $ExitCode). log: $LogFile"
exit $ExitCode
