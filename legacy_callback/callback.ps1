<#
.SYNOPSIS  เปิด callback endpoint (Flow 2) — รัน uvicorn ค้างไว้รับผล approve/reject
.DESCRIPTION
  เปิดค้าง (blocking) — ปิดด้วย Ctrl+C. ต้อง expose ออกเน็ตให้ Power Automate เข้าถึง
  (cloudflared/ngrok ชี้มาที่พอร์ตนี้) แล้วเอา public URL ไปใส่ใน PA flow.
.EXAMPLE
  .\legacy_callback\callback.ps1
  .\legacy_callback\callback.ps1 -Port 9000
#>
[CmdletBinding()]
param(
    [int]$Port = 8080,
    [string]$ListenHost = "0.0.0.0"
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$SrcDir = Join-Path $ProjectRoot "legacy_callback"

Write-Host "เปิด callback endpoint ที่ http://${ListenHost}:$Port  (Ctrl+C เพื่อปิด)"
Write-Host "endpoint รับผล: POST /approval/callback  (Bearer = CALLBACK_TOKEN ใน .env)"
& py -m uvicorn callback_http_app:app --app-dir $SrcDir --host $ListenHost --port $Port
exit $LASTEXITCODE
