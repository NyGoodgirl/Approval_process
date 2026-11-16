<#
.SYNOPSIS  พิมพ์สถานะคำขอ + แถว target ล่าสุดจาก Azure SQL (read-only)
.EXAMPLE
  .\run\status.ps1
  .\run\status.ps1 -Limit 30
#>
[CmdletBinding()]
param(
    [int]$Limit = 15
)
$ErrorActionPreference = "Stop"

# ตั้ง console + Python I/O เป็น UTF-8 กันข้อความไทยเพี้ยน (Ñ Ó ý)
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $ScriptDir "_status.py"
& py $Helper $Limit
exit $LASTEXITCODE
