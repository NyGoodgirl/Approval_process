<#
.SYNOPSIS  Demo ครบวงจร Flow 1 + Flow 4 — ส่งการ์ด (หมดอายุทันที) แล้ว expire+resend
.DESCRIPTION
  1) send_card ด้วย --expiry-hours 0  -> การ์ด v1 เข้า Teams, หมดอายุทันที
  2) expire_and_resend --source-key   -> v1 EXPIRED, resend v2 เข้า Teams
  ผลลัพธ์: เห็นการ์ด 2 ใบใน Teams (พิสูจน์ยิง Power Automate จริง)

  -DryRun = ไม่ยิง PA (ดู flow เฉย ๆ ไม่มีการ์ดเข้า Teams)
.EXAMPLE
  .\run\demo.ps1
  .\run\demo.ps1 -DryRun
  .\run\demo.ps1 -SourceKey HR_POSITION -RoutingValue 1000 -Cycle 2026-12
#>
[CmdletBinding()]
param(
    [string]$SourceKey    = "HR_POSITION",
    [string]$RoutingValue = "1000",
    [string]$Cycle        = "2026-12",
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Send   = Join-Path $ProjectRoot "src\send_card.py"
$Expire = Join-Path $ProjectRoot "src\expire_and_resend.py"

$dry = @()
# -DryRun ของ demo = ไม่ยิง PA แต่ต้องมีการ์ดจริงให้ขั้น expire ทำงาน จึงใช้ --no-send (ไม่ใช่ --dry-run ที่ดูแผนอย่างเดียว)
if ($DryRun) { $dry = @("--no-send") }

Write-Host "`n[1/2] ส่งการ์ด v1 (expiry 0 = หมดอายุทันที) ..." -ForegroundColor Cyan
& py $Send --source-key $SourceKey --routing-value $RoutingValue --cycle $Cycle `
    --expiry-hours 0 @dry
if ($LASTEXITCODE -ne 0) { Write-Error "send_card ล้มเหลว (exit $LASTEXITCODE)"; exit $LASTEXITCODE }

Write-Host "`n[2/2] expire + resend (v1 -> EXPIRED, ส่ง v2) ..." -ForegroundColor Cyan
& py $Expire --source-key $SourceKey @dry
$code = $LASTEXITCODE

Write-Host "`nเสร็จ. ถ้าไม่ใช่ -DryRun ควรเห็นการ์ด 2 ใบใน Teams (v1 + v2)" -ForegroundColor Green
Write-Host "ตรวจสถานะ: .\run\status.ps1"
exit $code
