<#
.SYNOPSIS  Demo merge after approve + log ด้วยข้อมูลจริง (company DEMO1)
.DESCRIPTION
  รอบ 1: insert 3 | รอบ 2: update 1 + delete 1 (track delete) + nochange 1
  โชว์ target + scan_load_log แล้ว cleanup DEMO1 อัตโนมัติ
  ไม่ยิง Power Automate / ไม่แตะข้อมูล-คอนฟิกจริง
.EXAMPLE
  .\run\demo-merge.ps1
#>
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $ScriptDir "_demo_merge.py"
& py $Helper
exit $LASTEXITCODE
