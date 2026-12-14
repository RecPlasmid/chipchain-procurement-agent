<#
.SYNOPSIS
  初始化本地联调用的独立 MySQL 实例（端口 3307）并导入芯链业务库。

.DESCRIPTION
  仓库只提供 chip_supply_db.sql（纯 INSERT，无 DDL）。本脚本：
  1. 用 .local/mysql-data 作为独立 datadir，避免影响本机已有 3306 实例；
  2. 执行 .local/schema_chip_supply.sql 建表，再导入数据；
  3. 创建 agent_db（Agent 会话/决策证据库）与最小权限账号 chipchain_mcp。

.PARAMETER MysqlHome
  MySQL 8.0 安装目录（需含 bin/mysqld.exe）。
.PARAMETER Port
  本地实例端口，默认 3307，需与 .env 中 MYSQL_PORT/DECISION_DB_PORT 一致。
#>
[CmdletBinding()]
param(
    [string]$MysqlHome = "D:\Path\mysql-8.0.34-winx64",
    [int]$Port = 3307,
    [string]$RootPassword = "ChipChain#Dev2024",
    [string]$DecisionPassword = "ChipChain#Mcp2024"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$LocalDir = Join-Path $RepoRoot ".local"
$DataDir = Join-Path $LocalDir "mysql-data"
$LogDir = Join-Path $LocalDir "logs"
$Mysqld = Join-Path $MysqlHome "bin\mysqld.exe"
$Mysql = Join-Path $MysqlHome "bin\mysql.exe"

if (-not (Test-Path $Mysqld)) { throw "找不到 mysqld.exe：$Mysqld" }
New-Item -ItemType Directory -Force $LocalDir, $LogDir | Out-Null

function Test-Port([int]$p) {
    (Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) -ne $null
}

function Invoke-Sql([string]$Database, [string]$Query, [switch]$AsRootPassword) {
    $args = @("--host=127.0.0.1", "--port=$Port", "--user=root", "--default-character-set=utf8mb4")
    if ($AsRootPassword) { $args += "--password=$RootPassword" }
    if ($Database) { $args += $Database }
    & $Mysql @args -e $Query
}

if (-not (Test-Path (Join-Path $DataDir "mysql"))) {
    Write-Host "[mysql] 初始化数据目录 $DataDir"
    & $Mysqld --initialize-insecure --basedir="$MysqlHome" --datadir="$DataDir" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "mysqld --initialize-insecure 失败" }
}

if (-not (Test-Port $Port)) {
    Write-Host "[mysql] 启动实例（端口 $Port）"
    New-Item -ItemType Directory -Force (Join-Path $LocalDir "run") | Out-Null
    $proc = Start-Process -FilePath $Mysqld -WindowStyle Hidden -ArgumentList @(
        "--basedir=$MysqlHome", "--datadir=$DataDir", "--port=$Port", "--mysqlx=OFF",
        "--skip-log-bin", "--character-set-server=utf8mb4",
        "--collation-server=utf8mb4_0900_ai_ci"
    ) -RedirectStandardOutput (Join-Path $LogDir "mysqld.out.log") `
      -RedirectStandardError (Join-Path $LogDir "mysqld.err.log") -PassThru
    Set-Content -Path (Join-Path $LocalDir "run\mysql.pid") -Value $proc.Id
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Port $Port)) {
        if ((Get-Date) -gt $deadline) { throw "MySQL 未在 60 秒内监听 $Port" }
        Start-Sleep -Milliseconds 500
    }
} else {
    Write-Host "[mysql] 端口 $Port 已在监听"
}

# 首次启动 root 无密码；设置密码后后续启动沿用。
try {
    Invoke-Sql "" "SELECT 1" -ErrorAction Stop | Out-Null
    Write-Host "[mysql] 设置 root 密码并创建数据库/账号"
    Invoke-Sql "" "ALTER USER 'root'@'localhost' IDENTIFIED BY '$RootPassword';
        CREATE DATABASE IF NOT EXISTS chip_supply_db CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
        CREATE DATABASE IF NOT EXISTS agent_db CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
        CREATE USER IF NOT EXISTS 'chipchain_mcp'@'%' IDENTIFIED BY '$DecisionPassword';
        CREATE USER IF NOT EXISTS 'chipchain_mcp'@'localhost' IDENTIFIED BY '$DecisionPassword';
        GRANT SELECT,INSERT,UPDATE ON agent_db.* TO 'chipchain_mcp'@'%';
        GRANT SELECT,INSERT,UPDATE ON agent_db.* TO 'chipchain_mcp'@'localhost';
        FLUSH PRIVILEGES;"
} catch {
    Write-Host "[mysql] root 已有密码，跳过初始化密码"
}

# 建表（幂等）
$schema = Join-Path $LocalDir "schema_chip_supply.sql"
cmd /c "`"$Mysql`" --host=127.0.0.1 --port=$Port --user=root --password=$RootPassword --default-character-set=utf8mb4 chip_supply_db < `"$schema`"" 2>$null
if ($LASTEXITCODE -ne 0) { throw "导入表结构失败：$schema" }

# 导入数据（统一转成无 BOM UTF-8，避免 mysql 客户端按 GBK 解析）
$dumpSource = Join-Path $RepoRoot "chip_supply_db.sql"
$dumpUtf8 = Join-Path $LocalDir "chip_supply_db_utf8.sql"
$text = Get-Content $dumpSource -Raw -Encoding utf8
[System.IO.File]::WriteAllText($dumpUtf8, $text, (New-Object System.Text.UTF8Encoding($false)))
cmd /c "`"$Mysql`" --host=127.0.0.1 --port=$Port --user=root --password=$RootPassword --default-character-set=utf8mb4 chip_supply_db < `"$dumpUtf8`"" 2>$null
if ($LASTEXITCODE -ne 0) { throw "导入业务数据失败：$dumpUtf8" }

Write-Host "[mysql] 完成。校验："
Invoke-Sql "chip_supply_db" "SELECT (SELECT COUNT(*) FROM part) AS parts, (SELECT COUNT(*) FROM supplier) AS suppliers, (SELECT COUNT(*) FROM purchase_order) AS orders;"
