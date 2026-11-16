<#
.SYNOPSIS  สร้าง monthly snapshot NON_SAP_<yyyyMM> — wrapper ของ src/snapshot.py
.DESCRIPTION
  ถ่ายภาพ target หลัง merge ลงตาราง dbo.NON_SAP_<yyyyMM> (เก็บ is_active=1)
  exit code: 0 = สำเร็จ/SKIPPED · 2 = BLOCKED (guard ไม่ครบ) · 1 = FAILED/error
.PARAMETER Cycle    cycle เช่น 2026-10 (บังคับ)
.PARAMETER Overwrite  ทับตารางที่มีอยู่แล้ว (default skip)
.PARAMETER Force      ข้าม guard ความครบ (ยืนยันโดยคน)
.EXAMPLE
  .\run\snapshot.ps1 -Cycle 2026-10
  .\run\snapshot.ps1 -Cycle 2026-10 -Overwrite
  .\run\snapshot.ps1 -Cycle 2026-10 -Force
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Cycle,
    [switch]$Overwrite,
    [switch]$Force
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\snapshot.py"
$PyArgs = @($Script, "--cycle", $Cycle)
if ($Overwrite) { $PyArgs += "--overwrite" }
if ($Force)     { $PyArgs += "--force" }
& py @PyArgs
exit $LASTEXITCODE
