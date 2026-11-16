<#
.SYNOPSIS  ล้างแถวเก่าของ append-only tables (เก็บ 1 ปี) — wrapper ของ src/retention_purge.py
.DESCRIPTION
  ล้าง approval.scan_load_log (finished_at_utc) + approval.approval_log (received_at_utc)
  ที่อายุเกิน -Days วัน. ไม่แตะ status/target/snapshot. ดู docs/design_retention.md
.EXAMPLE
  .\run\retention.ps1 -DryRun            # ดูว่าจะลบกี่แถว
  .\run\retention.ps1                     # ลบจริง เก็บ 365 วัน
  .\run\retention.ps1 -Days 180
  .\run\retention.ps1 -BatchSize 10000
#>
[CmdletBinding()]
param(
    [int]$Days,
    [int]$BatchSize,
    [int]$MaxBatches,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $ProjectRoot "src\retention_purge.py"
$PyArgs = @($Script)
if ($PSBoundParameters.ContainsKey('Days'))       { $PyArgs += @("--days", $Days) }
if ($PSBoundParameters.ContainsKey('BatchSize'))  { $PyArgs += @("--batch-size", $BatchSize) }
if ($PSBoundParameters.ContainsKey('MaxBatches')) { $PyArgs += @("--max-batches", $MaxBatches) }
if ($DryRun) { $PyArgs += "--dry-run" }
& py @PyArgs
exit $LASTEXITCODE
