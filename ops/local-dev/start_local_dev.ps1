<#
.SYNOPSIS
  一键拉起本地联调所需的全部服务（MySQL 3307 → ERP mock → 可视化 MCP → ERP MCP → Web）。

.DESCRIPTION
  每个服务独立进程、日志写入 .local/logs，PID 记录在 .local/run/*.pid，
  可用 stop_local_dev.ps1 统一停止。要求已按 ops/local-dev/README.md 生成 .env。

.PARAMETER Python
  Python 解释器，默认仓库内 .venv\Scripts\python.exe。
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [string]$MysqlHome = "D:\Path\mysql-8.0.34-winx64"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$LogDir = Join-Path $RepoRoot ".local\logs"
$RunDir = Join-Path $RepoRoot ".local\run"
New-Item -ItemType Directory -Force $LogDir, $RunDir | Out-Null

if (-not $Python) { $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe" }
if (-not (Test-Path $Python)) { throw "找不到 Python：$Python（先执行 python -m venv .venv 并安装依赖）" }
if (-not (Test-Path (Join-Path $RepoRoot ".env"))) {
    throw "缺少 .env，请先执行：$Python ops\local-dev\bootstrap_env.py --api-key <KEY>"
}

# 回环直连，避免系统代理把 127.0.0.1 请求劫持成 502
$env:NO_PROXY = "localhost,127.0.0.1,::1"
$env:no_proxy = $env:NO_PROXY
$env:PYTHONPATH = Join-Path $RepoRoot "src"
$env:PYTHONIOENCODING = "utf-8"

function Test-Port([int]$p) {
    (Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) -ne $null
}

function Wait-Port([string]$Name, [int]$Port, [int]$Seconds = 180) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while (-not (Test-Port $Port)) {
        if ((Get-Date) -gt $deadline) { throw "$Name 未在 $Seconds 秒内监听 $Port，查看 .local\logs" }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "[ok] $Name 已就绪（:$Port）"
}

function Start-Service-Process([string]$Name, [string[]]$Arguments) {
    $pidFile = Join-Path $RunDir "$Name.pid"
    if (Test-Path $pidFile) {
        $old = Get-Content $pidFile -ErrorAction SilentlyContinue
        if ($old -and (Get-Process -Id $old -ErrorAction SilentlyContinue)) {
            Write-Host "[skip] $Name 已在运行（PID $old）"
            return
        }
    }
    Write-Host "[start] $Name"
    $proc = Start-Process -FilePath $Python -ArgumentList $Arguments -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir "$Name.out.log") `
        -RedirectStandardError (Join-Path $LogDir "$Name.err.log")
    Set-Content -Path $pidFile -Value $proc.Id
}

# 1. MySQL
if (-not (Test-Port 3307)) {
    & (Join-Path $PSScriptRoot "init_local_mysql.ps1") -MysqlHome $MysqlHome
}
Wait-Port "MySQL" 3307 60

# 2. ERP 兼容服务
Start-Service-Process "erp-mock" @("-m", "uvicorn", "ops.local-dev.erp_mock.app:app",
    "--host", "127.0.0.1", "--port", "8082")
Wait-Port "ERP mock" 8082 60

# 3. 可视化 MCP（本地占位实现）
Start-Service-Process "chart-mcp" @("ops\local-dev\chart_mcp\app.py")
Wait-Port "可视化 MCP" 9000 60

# 4. ERP MCP
Start-Service-Process "erp-mcp" @("-m", "mcp_server.server_main")
Wait-Port "ERP MCP" 8000 120

# 5. Web（后端 8090 + 前端 3000）
Start-Service-Process "web" @("start_web.py")
Wait-Port "Web 后端" 8090 180
Wait-Port "Web 前端" 3000 120

Write-Host ""
Write-Host "工作台：   http://127.0.0.1:3000"
Write-Host "API 文档： http://127.0.0.1:8090/docs"
Write-Host "验证：     $Python ops\local-dev\verify_local_e2e.py --username dev_procurement_01"
Write-Host "停止：     $((Join-Path $PSScriptRoot 'stop_local_dev.ps1'))"
