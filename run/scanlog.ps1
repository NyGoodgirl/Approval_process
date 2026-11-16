<#
.SYNOPSIS  ดู log การ merge (approval.scan_load_log)
.EXAMPLE
  .\run\scanlog.ps1
  .\run\scanlog.ps1 -Limit 50
  .\run\scanlog.ps1 -Cycle 2027-01
#>
[CmdletBinding()]
param(
    [int]$Limit = 20,
    [string]$Cycle = ""
)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $ScriptDir "_scanlog.py"
& py $Helper $Limit $Cycle
exit $LASTEXITCODE
