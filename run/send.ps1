<#
.SYNOPSIS  ส่งการ์ดขออนุมัติ (Flow 1) — wrapper ของ src/send_card.py
.DESCRIPTION
  ใช้ได้เฉพาะบริษัทที่ยังไม่มีการ์ดของรอบนั้น (มีแล้ว = ปฏิเสธก่อนส่ง และบอกคำสั่งที่ควรใช้)
  -DryRun  ดูแผนเท่านั้น ไม่เขียน DB ไม่ส่งอะไร
  -NoSend  ทดสอบ: บันทึก snapshot + การ์ด PENDING จริง แต่ไม่ยิง Power Automate
.EXAMPLE
  .\run\send.ps1 -SourceKey SAP_0250 -RoutingValue 0250 -Cycle 2026-11 -DryRun
  .\run\send.ps1 -SourceKey SAP_0250 -RoutingValue 0250 -Cycle 2026-11
  .\run\send.ps1 -SourceKey SAP_0250 -RoutingValue 0250 -Cycle 2026-11 -NoSend -ExpiryHours 0
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SourceKey,
    [Parameter(Mandatory = $true)][string]$RoutingValue,
    [Parameter(Mandatory = $true)][string]$Cycle,
    [int]$ExpiryHours = 24,
    [switch]$ExportView,
    [switch]$NoExportView,
    [switch]$DryRun,
    [switch]$NoSend
)
$ErrorActionPreference = "Stop"
if ($DryRun -and $NoSend) { Write-Error "ใช้ -DryRun กับ -NoSend พร้อมกันไม่ได้"; exit 2 }
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\send_card.py"

# request_id ประกอบจาก source_key:routing_value โดย send_card เอง (ไม่เปิดให้ตั้งเอง)
$PyArgs = @($Script, "--source-key", $SourceKey, "--routing-value", $RoutingValue,
            "--cycle", $Cycle, "--expiry-hours", $ExpiryHours)
if ($ExportView)       { $PyArgs += "--export-view" }
if ($NoExportView)     { $PyArgs += "--no-export-view" }
if ($DryRun)           { $PyArgs += "--dry-run" }
if ($NoSend)           { $PyArgs += "--no-send" }

& py @PyArgs
exit $LASTEXITCODE
