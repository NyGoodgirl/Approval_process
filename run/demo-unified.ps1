<#
.SYNOPSIS  Demo unified ครบวงจร (merge → closures → snapshot) ด้วยข้อมูล DEMO_* — ไม่ cleanup
.DESCRIPTION
  seed DEMO_B(D1000)=3 vendor + DEMO_C(D2000)=2 cost center (cycle 2050-01)
  แล้ว merge → closures → snapshot (force) แล้ว dump ผลให้ดู
  **คงข้อมูลไว้ใน DB** (ไว้เข้าไปดูเอง) — ใช้ src.v_SOURCE_B/C ที่มีอยู่แล้ว ไม่แตะ source จริง
  ล้างทีหลัง: รัน seed ซ้ำ (ล้างเฉพาะ DEMO_*) หรือดู docs/unified_operations_guide.md
.PARAMETER SeedOnly   เฉพาะ seed (ไม่ merge/snapshot)
.PARAMETER ShowOnly   เฉพาะ dump ผล (ไม่ seed/merge)
.EXAMPLE
  .\run\demo-unified.ps1            # seed + run + show
  .\run\demo-unified.ps1 -ShowOnly  # ดูผลที่มีอยู่
#>
[CmdletBinding()]
param(
    [switch]$SeedOnly,
    [switch]$ShowOnly
)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($ShowOnly) {
    & py (Join-Path $ScriptDir "_demo_unified_show.py")
    exit $LASTEXITCODE
}

& py (Join-Path $ScriptDir "_demo_unified_seed.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($SeedOnly) {
    Write-Host "seed เสร็จ (ดูผลด้วย .\run\demo-unified.ps1 -ShowOnly)"
    exit 0
}

& py (Join-Path $ScriptDir "_demo_unified_run.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& py (Join-Path $ScriptDir "_demo_unified_show.py")
exit $LASTEXITCODE
