<#
.SYNOPSIS  รัน unified merge → non_sap_target — wrapper ของ src/unified_load.py
.DESCRIPTION
  3 โหมด:
    -SourceKey + -Company : merge 1 คู่
    -All                  : merge ทุก (source, company) ที่ active ของ cycle นี้
    -Closures             : ปิดบริษัทที่ถึงรอบปิด (closed_from_cycle <= cycle)
.EXAMPLE
  .\run\unified.ps1 -SourceKey SOURCE_B -Company 1000 -Cycle 2027-01
  .\run\unified.ps1 -All -Cycle 2027-01 -DryRun
  .\run\unified.ps1 -Closures -Cycle 2027-01
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Cycle,
    [string]$SourceKey,
    [string]$Company,
    [switch]$All,
    [switch]$Closures,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\unified_load.py"
$PyArgs = @($Script, "--cycle", $Cycle)
if ($Closures)      { $PyArgs += "--closures" }
elseif ($All)       { $PyArgs += "--all" }
else {
    if (-not ($SourceKey -and $Company)) {
        Write-Error "ต้องมี -SourceKey และ -Company (หรือใช้ -All / -Closures)"; exit 1
    }
    $PyArgs += @("--source-key", $SourceKey, "--company", $Company)
}
if ($DryRun) { $PyArgs += "--dry-run" }
& py @PyArgs
exit $LASTEXITCODE
