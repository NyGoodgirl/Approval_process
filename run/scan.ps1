<#
.SYNOPSIS  รัน scan/load (merge วันที่ 1) — wrapper ของ src/scan_load.py
.EXAMPLE
  .\run\scan.ps1 -Cycle 2027-01
  .\run\scan.ps1 -Cycle 2027-01 -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Cycle,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\scan_load.py"
$PyArgs = @($Script, "--cycle", $Cycle)
if ($DryRun) { $PyArgs += "--dry-run" }
& py @PyArgs
exit $LASTEXITCODE
