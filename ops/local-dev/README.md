# 本地联调环境（Local Dev）

仓库原本要求三件外部依赖：**Java ERP 后端**、**OpenSandbox 集群**、**魔塔社区可视化 MCP**。
这三样都不在仓库里，因此在一台干净的 Windows 开发机上无法直接跑通采购闭环。

本目录用最小的本地替身补齐这三点，让 `自然语言 → 比价 → 人工审批 → 建单 → 证据链`
全链路可以在单机离线跑通，同时**不改动生产路径的语义**。

| 缺失依赖 | 本地替身 | 说明 |
| --- | --- | --- |
| Java ERP（chip_supply_db REST） | `erp_mock/`（FastAPI + MySQL） | 复刻 MCP 工具真正调用的 12 个端点，含幂等键、服务账号鉴权、服务端生成金额/创建人 |
| OpenSandbox 容器沙箱 | `src/agent/backends/local_sandbox.py`（`SANDBOX_BACKEND=local`） | 真实目录树 + 本机 shell，实现 `SandboxBackendProtocol`；生产环境该开关被强制忽略 |
| 魔塔社区 analysis MCP（27 个图表工具） | `chart_mcp/`（FastMCP 占位 5 个工具） | 满足 `generate_*` 工具契约，返回结构化图表描述 |
| MySQL（agent_db + chip_supply_db） | `init_local_mysql.ps1` | 独立 datadir `.local/mysql-data`，端口 3307，不碰本机已有 3306 |

## 1. 前置条件

- Python 3.11–3.13（本次验证 3.13.5），Node.js 18+
- MySQL 8.0.19+ 的**安装目录**（只借用其 `mysqld.exe`/`mysql.exe`，不注册服务）
- 一份 DeepSeek（或 OpenAI 兼容）API Key

## 2. 首次准备

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # 或按 pyproject.toml 安装
npm --prefix frontend install

# 生成本地 .env（MySQL 指向 3307、沙箱走本地后端、ERP 指向 8082）
.\.venv\Scripts\python.exe ops\local-dev\bootstrap_env.py --api-key sk-xxxx

# 初始化本地 MySQL：建库建表、导入 chip_supply_db.sql、建最小权限账号
.\ops\local-dev\init_local_mysql.ps1 -MysqlHome "D:\Path\mysql-8.0.34-winx64"
```

> `chip_supply_db.sql` 只有 `INSERT`（无 DDL），表结构由 `.local/schema_chip_supply.sql` 反推补全；
> `init_local_mysql.ps1` 会把它重写为无 BOM UTF-8 再导入，避免 mysql 客户端按 GBK 解析中文。

## 3. 启动 / 停止

```powershell
.\ops\local-dev\start_local_dev.ps1        # MySQL 3307 → ERP mock 8082 → 图表 MCP 9000 → ERP MCP 8000 → Web 8090/3000
.\ops\local-dev\stop_local_dev.ps1         # 只停应用服务，保留 MySQL
.\ops\local-dev\stop_local_dev.ps1 -IncludeMysql
```

也可以逐个手工启动（与 README 一致）：

```powershell
$env:NO_PROXY = "localhost,127.0.0.1,::1"; $env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m uvicorn ops.local-dev.erp_mock.app:app --port 8082
.\.venv\Scripts\python.exe ops\local-dev\chart_mcp\app.py
.\.venv\Scripts\python.exe -m mcp_server.server_main
.\.venv\Scripts\python.exe start_web.py
```

## 4. 验收脚本

| 脚本 | 覆盖内容 |
| --- | --- |
| `verify_local_e2e.py` | 注册登录 → 输入护栏问候 → 沙箱路径比价 → HITL 审批中断 → 批准建单 → 证据详情/生命周期/策略回放/导出（18 项断言） |
| `verify_budget_guard.py` | 预算不足反例：无合格候选、`minimumFeasibleBudget=7900`、不调用 `order_create`、不产生审批中断 |
| `verify_restart_persistence.py` | 重启后历史决策证据、审批/派发事件、订单关联仍可读（不退回进程内快照） |

```powershell
$env:NO_PROXY = "localhost,127.0.0.1,::1"
.\.venv\Scripts\python.exe ops\local-dev\verify_local_e2e.py --username dev_demo_01
.\.venv\Scripts\python.exe ops\local-dev\verify_budget_guard.py
.\.venv\Scripts\python.exe ops\local-dev\verify_restart_persistence.py
```

浏览器：<http://127.0.0.1:3000> → 注册任意账号 → 输入
“帮我采购500片六轴惯性传感器，预算9000元，要求两周内交付。先核验库存和供应商，给出方案后创建采购单。”

## 5. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| `/auth/login` 返回 **502**，MCP 启动失败 | 本机系统代理（Clash 等）劫持了回环请求。`httpx` 不读 Windows `ProxyOverride`，需在 `.env` 中设置 `NO_PROXY=localhost,127.0.0.1,::1`（`bootstrap_env.py` 已写入） |
| ERP mock 报 `500 Internal Server Error` | 数据库连接参数缺失。`erp_mock` 会读项目 `.env` 的 `MYSQL_*`，确保 `.env` 存在且端口为 3307 |
| `ERP 服务熔断保护中` | 连续 5 次 ERP 失败后熔断 30 秒（`http_base.py` 的设计行为）。修好上游后等待 30 秒或重启 ERP MCP |
| 后端启动报 `MCP 工具就绪：分析 0` | 请确认 `ANALYSIS_MCP_URL` 指向运行中的图表 MCP；`create_unified_chart_tool` 会拒绝空图表工具集合 |
| 单元测试 `test_agent_preparation` / `test_runtime_pool` 失败 | 本地沙箱开关来自 `.env`。跑测试前显式覆盖：`$env:SANDBOX_BACKEND="opensandbox"` |
| `mysqld` 启动后立刻退出 | 查看 `.local\logs\mysqld.err.log`；多为 datadir 已被其他实例占用或端口冲突 |

本地沙箱目录（`.local\sandboxes\local-*`）按用户/预热池生成，正常退出时会回收；
进程被强杀后可能残留，直接删除这些目录即可，下次请求会自动重建。

## 6. 与生产路径的边界

- `SANDBOX_BACKEND=local` 在 `APP_ENV=production` 下被忽略（`sandbox_setup.local_sandbox_enabled()`），
  且本地沙箱没有容器隔离、网络隔离与资源配额，**只能用于开发与验收**。
- `erp_mock` 是接口契约替身，不是 ERP 实现：写操作只落到 `purchase_order`/`order_detail`，
  没有真实库存扣减、供应商协同与财务结算。
- `chart_mcp` 只返回结构化描述，不生成图片产物。
