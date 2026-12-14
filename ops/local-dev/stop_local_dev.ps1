<#
.SYNOPSIS
  停止 start_local_dev.ps1 拉起的服务（按 .local/run/*.pid）。
.PARAMETER IncludeMysql
  同时停止本地 MySQL 实例（默认保留，避免每次重新初始化）。
#>
[CmdletBinding()]
param([switch]$IncludeMysql)

$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$RunDir = Join-Path $RepoRoot ".local\run"

$names = @("web", "erp-mcp", "chart-mcp", "erp-mock")
if ($IncludeMysql) { $names += "mysql" }

foreach ($name in $names) {
    $pidFile = Join-Path $RunDir "$name.pid"
    if (-not (Test-Path $pidFile)) { continue }
    $processId = Get-Content $pidFile
    if (-not $processId) { Remove-Item $pidFile -Force; continue }
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if ($process) {
        Write-Host "[stop] $name（PID $processId）"
        # start_web.py 会派生 uvicorn / vite，需要连同子进程一起结束
        & taskkill /PID $processId /T /F 2>$null | Out-Null
    }
    Remove-Item $pidFile -Force
}

if ($IncludeMysql) {
    Write-Host "[stop] mysql 实例（端口 3307）"
    Get-NetTCPConnection -State Listen -LocalPort 3307 -ErrorAction SilentlyContinue |
        ForEach-Object { & taskkill /PID $_.OwningProcess /F 2>$null | Out-Null }
}
Write-Host "完成"
