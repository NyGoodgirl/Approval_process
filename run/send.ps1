<#
.SYNOPSIS  ส่งการ์ดขออนุมัติ (Flow 1) — wrapper ของ src/send_card.py
.EXAMPLE
  .\run\send.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-11
  .\run\send.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-11 -DryRun
  .\run\send.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-11 -ExpiryHours 0
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SourceKey,
    [Parameter(Mandatory = $true)][string]$RoutingValue,
    [Parameter(Mandatory = $true)][string]$Cycle,
    [int]$ExpiryHours = 24,
    [switch]$ExportView,
    [switch]$NoExportView,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\send_card.py"

# request_id ประกอบจาก source_key:routing_value โดย send_card เอง (ไม่เปิดให้ตั้งเอง)
$PyArgs = @($Script, "--source-key", $SourceKey, "--routing-value", $RoutingValue,
            "--cycle", $Cycle, "--expiry-hours", $ExpiryHours)
if ($ExportView)       { $PyArgs += "--export-view" }
if ($NoExportView)     { $PyArgs += "--no-export-view" }
if ($DryRun)           { $PyArgs += "--dry-run" }

& py @PyArgs
exit $LASTEXITCODE
