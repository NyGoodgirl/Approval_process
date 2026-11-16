<#
.SYNOPSIS  ดู log unified — scan_load_log (merge/closure/snapshot) + freshness + SLA history
.DESCRIPTION
  โชว์ 4 ส่วนต่อ source ที่ filter: log merge/closure, log snapshot, SLA history, freshness flag
  (ผลเขียนลง _show_log_out.txt ด้วย). -Filter เป็น prefix match ของ source_key
.EXAMPLE
  .\run\show-log.ps1                      # default filter = DEMO_
  .\run\show-log.ps1 -Filter HR_POSITION
  .\run\show-log.ps1 -Filter SOURCE_
#>
[CmdletBinding()]
param(
    [string]$Filter = "DEMO_"
)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $ScriptDir "_show_log.py"
& py $Helper $Filter
exit $LASTEXITCODE
