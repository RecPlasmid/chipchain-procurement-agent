# 本地跑通记录与建设建议

> 目标：在单台 Windows 开发机上把 ChipChain Procurement Agent 的
> “自然语言需求 → 物料/库存/供应商核验 → 确定性比价 → 人工审批 → 创建待审核订单 → 决策证据链”
> 整条链路真实跑起来，并据此给出可执行的改进建议。
>
> 结论：**已跑通**。E2E 18/18 断言通过，负例（预算不足）与重启一致性均通过，
> 单元/集成测试 383 通过、6 失败（全部为文档/测试自身问题，已定位）。本机改动集中在
> `ops/local-dev/` 与一个可选沙箱后端 `src/agent/backends/local_sandbox.py`，生产路径默认行为不变。

---

## 1. 环境事实

| 项 | 实测值 |
| --- | --- |
| OS / Shell | Windows（PowerShell **5.1**，UTF-8 脚本必须带 BOM） |
| Python | 3.13.5（`.venv`，按 `pyproject.toml` 装了约 60 个包即可跑通全部业务路径） |
| Node | v20.19.6 / npm 10.8.2 |
| MySQL | 本机自带 8.0.34 安装目录，另起独立实例 **3307**（datadir `.local/mysql-data`，不动已有 3306） |
| Docker | 客户端在、daemon 未运行 → OpenSandbox 无法在本机拉起 |
| 系统代理 | 用户级代理 `127.0.0.1:7890` 开启 → 回环请求被劫持（见 §4） |
| 模型 | `api.deepseek.com/v1`，`deepseek-flash` 可用（`thinking: disabled` 被接受） |

## 2. 仓库原本跑不通的三个断点

1. **没有 ERP 实现**：`src/mcp_server/*` 全部通过 `JAVA_API_BASE_URL` 调 Java 后端
   （`/auth/login` 服务账号、`/parts/search`、`/inventory/page`、`/orders/create` …），
   仓库只带了数据 `chip_supply_db.sql`，**连 DDL 都没有**（纯 `INSERT`，9 张表反推补全）。
   没有 ERP，MCP Server 的 lifespan 直接抛错，后端启动时 `precompute_agent_context()` 失败。
2. **没有 OpenSandbox**：全链路请求（含”采购”）一律走沙箱路径（`request_routing._WRITE` 命中“采购”），
   而沙箱创建依赖容器镜像与 OpenSandbox Server。
3. **没有可视化 MCP**：`create_unified_chart_tool()` 在工具集合为空时 **raise**
   （`MCP service did not provide any supported visualization tools`），`ANALYSIS_MCP_URL` 为空同样启动失败。

## 3. 本次新增/改动的文件

| 文件 | 作用 |
| --- | --- |
| `ops/local-dev/erp_mock/app.py` | ERP 契约替身（FastAPI + MySQL）：12 个端点、服务账号鉴权、`Idempotency-Key` 幂等、`X-ERP-Audit-Ref`、服务端生成金额/创建人/状态（只允许建“待审核”） |
| `ops/local-dev/chart_mcp/app.py` | 可视化 MCP 占位（`generate_bar/column/line/pie_chart`、`generate_spreadsheet`） |
| `ops/local-dev/schema_chip_supply.sql` | 由 dump 的列清单反推的 `chip_supply_db` DDL（user/supplier/part/inventory/customer/purchase_order/order_detail/logistics/chip_dataset） |
| `ops/local-dev/init_local_mysql.ps1` | 初始化独立 MySQL 实例、建库建表、导入数据、建最小权限账号 `chipchain_mcp` |
| `ops/local-dev/start_local_dev.ps1` / `stop_local_dev.ps1` | 一键起停 5 个进程（PID 落 `.local/run`，日志落 `.local/logs`） |
| `ops/local-dev/bootstrap_env.py` | 幂等生成 `.env`（含 `NO_PROXY`、本地沙箱开关、决策库账号） |
| `ops/local-dev/verify_local_e2e.py` | 端到端验收（18 项断言，含证据链/回放/导出） |
| `ops/local-dev/verify_budget_guard.py` | 预算不足负例（不得下单、给出最低可行预算） |
| `ops/local-dev/verify_restart_persistence.py` | 重启后证据链一致性 |
| `ops/local-dev/README.md` | 本地联调说明（含 6 个常见故障） |
| `src/agent/backends/local_sandbox.py` | **新增**：本地文件系统沙箱后端，实现 `SandboxBackendProtocol`（ls/read/write/edit/glob/grep/delete/execute + 异步版本），路径约束在沙箱根内 |
| `src/agent/backends/sandbox_setup.py` | 增加 `local_sandbox_enabled()` 分支（`SANDBOX_BACKEND=local` 且非 `APP_ENV=production` 才生效，跳过镜像/venv/网络） |
| `src/agent/backends/sandbox_manager.py` | `local-*` 沙箱回收走目录删除，不再调用 OpenSandbox API |
| `.gitignore` | 忽略 `.local/`（MySQL datadir、沙箱目录、日志、截图） |

> 生产语义未变：`SANDBOX_BACKEND` 默认仍是 `opensandbox`；本地沙箱在 `APP_ENV=production` 下被拒绝并记 ERROR。

## 4. 跑通过程中踩到的坑（都已修复，可复现）

| 现象 | 根因 | 处理 |
| --- | --- | --- |
| MCP 启动即失败：`502 Bad Gateway for http://127.0.0.1:8082/api/auth/login` | 系统代理（Clash `127.0.0.1:7890`）生效；`httpx` 只读 `NO_PROXY`，不读 Windows 的 `ProxyOverride` | `.env` 写入 `NO_PROXY=localhost,127.0.0.1,::1`（并在启动脚本里显式设置） |
| `mysql ... < file` 在 PowerShell 报 `RedirectionNotSupported` | PowerShell 5.1 不支持 `<` 重定向 | 改用 `cmd /c "mysql ... < file"` |
| `.ps1` 里中文注释导致语法错误 | 脚本以无 BOM UTF-8 保存，PS 5.1 按 GBK 解析 | 统一写 UTF-8 **带 BOM** |
| ERP mock 重启后返回 500（随后触发“ERP 服务熔断保护中”） | 脚本启动时未注入 `ERP_DB_PASSWORD` | mock 改为自己 `load_dotenv()` 读项目 `.env`；也验证了 `http_base` 的 5 次失败→熔断 30 秒确实生效 |
| 单元测试 `test_runtime_pool` / `test_agent_preparation` 失败 | 测试直接读项目 `.env`，被本地开关（`SANDBOX_BACKEND=local`、`PREWARM_TARGET=1`、`REPLENISH=false`）影响 | 跑测试前覆盖为生产值；已写进 README 常见问题 |

## 5. 跑通证据

### 5.1 端到端（`verify_local_e2e.py` → 18/18）

```
PASS 注册/登录 dev_procurement_05
PASS 问候直出                你好！有什么可以帮你的吗？        （NeMo 输入护栏 → greeting 直出，未走业务模型）
PASS 触发人工审批中断         hitl_approval (action_requests=[order_create])
PASS 审批请求包含 order_create
PASS 比价工具已调用           task → procurement_compare → supplier_get ×2 → inventory_query
PASS 订单创建成功             {"id":..., "orderNumber":"POA2026...", "totalAmount":8530.0, "status":1, ...}
PASS 证据列表/详情/生命周期   CREATED → APPROVAL_REQUESTED → APPROVED → CLAIMED → ERP_DISPATCHED → SUCCEEDED
PASS 策略回放                 manifest.simulation = true，推荐一致、资格/排名不变
PASS 证据导出                 exportVersion=procurement-decision-export-v1
```

比价结果（`supplier-score-v1`，Q=500，预算 9000，交期 ≤14 天）：

| partId | 供应商 | 单价 | 总价 | MOQ | 交期 | 信用 | 总分 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 24 | 教学供应商·晶穹一号 | 17.06 | 8530 | 200 | 7 | A | **97.42** | 推荐（价格 32.42 + 交期 25 + 信用 25 + 库存/MOQ 15） |
| 23 | 教学供应商·云栈六号 | 15.80 | 7900 | 100 | 12 | A | 89.58 | 合格但排名第二（价格满分 35，交期仅 14.58） |

即：**更便宜的那家没有胜出**，规则引擎按权重稳定排序，模型只解释不改分——与设计一致。

### 5.2 负例（`verify_budget_guard.py`）

预算改 4000 元：两个候选均被“总价超过预算”淘汰，`recommendedPartId=null`，
`minimumFeasibleBudget=7900.0`，**未调用 `order_create`、未产生审批中断**。模型输出的比价表中两家均标 `❌ 超预算`。

### 5.3 重启一致性（`verify_restart_persistence.py`）

停掉全部应用服务（仅留 MySQL）→ `start_local_dev.ps1` 重新拉起 → 登录后仍能读到历史决策：
`CREATED`（未下单的预算不足决策）/ 完整 6 事件链（已下单决策）、`recommendedPartId=24`、回放记录均在。
说明证据链落在 MySQL 而不是进程内存。

### 5.4 数据落库

```text
purchase_order: 75 | POA20261208E6D749634E | 8530.00 | status=1(待审核) | created_by=2 | idempotency_key 已写
order_detail:   75 | part 24 | 500 | 17.06
agent_db: decisions=4, claims(SUCCEEDED)=3,
          events 覆盖 CREATED/APPROVAL_REQUESTED/APPROVED/CLAIMED/ERP_DISPATCHED/SUCCEEDED/REPLAYED/EXPORTED
```

### 5.5 前端（Chrome 实测）

- 登录页 → 注册/登录目录（scrypt + HttpOnly Cookie）正常；
- 发送“你好”得到直出回复；发送采购需求 → 渲染 **人工审批卡片**（订单总额 ¥8,530 / 预算结余 ¥470 / 500 片 / 单价 ¥17.06 / 审计信息折叠）；
- 点“确认创建待审核订单”→ 返回订单号与状态说明；
- 右上角“决策证据” → 生命周期、候选解释（97.42 vs 89.58 分项）、Trace、ERP 订单号与审计引用、策略回放“模拟·不触发审批或下单”。
- 截图：`.local/shots/01-login.png`、`02-chat-order-created.png`、`03-decision-evidence.png`

### 5.6 测试基线

```powershell
$env:PYTHONPATH="src;src/test"; $env:NO_PROXY="localhost,127.0.0.1,::1"
$env:SANDBOX_BACKEND="opensandbox"        # 排除本地沙箱开关对用例的影响
pytest -q src/test --ignore=test_chart_live --ignore=test_all_tools \
                   --ignore=test_chart_generator --ignore=test_request_classifier
# → 383 passed, 6 failed, 31 subtests passed (123s)
```

6 个失败全部与业务无关，且都能定位到仓库自身：

| 用例 | 原因 |
| --- | --- |
| `test_decision_docs` | 断言 README/设计文档列出 `prompt_bundle_versions` 等表，文档没同步（文档漂移） |
| `test_decision_schema` | 测试内置的“应创建表集合”比 `schema.py` 实际创建的表少（`evaluation_failures`、`thread_prompt_bindings`、`prompt_release_events`…），测试滞后于代码 |
| `test_logging` ×4 | 单独运行 **7/7 通过**；与全量一起跑失败 → 用例间状态污染（非平台问题） |

另有 2 个模块无法收集：

- `test_chart_generator.py`：依赖 `src/test/fixtures/chart_mcp_tools.json`，仓库里**没有这个文件**（README 却称其为“当前服务的 27 个原始工具 schema 快照”）。
- `test_request_classifier.py`：`from test.test_request_routing import ...`，但 `src/test` 不是包（无 `__init__.py`），`test` 解析到标准库同名包。

### 5.7 前端测试与构建

```powershell
cd frontend
npm run build                 # ✓ built in 3.25s，仅有 chunk > 500kB 的提示
node --test <显式列出的 12 个 *.test.js>   # → 45 个用例全通过
npm test                      # ✗ 在 Windows 直接失败（见下）
```

`npm test` 脚本是 `node --test src/api/*.test.js src/utils/*.test.js`，`cmd`/PowerShell 不会为原生程序展开通配符，
Windows 下报 `Could not find ...\*.test.js`。给显式文件列表后可跑，45/45 通过。

## 6. 建设建议

按“先能稳定跑 → 再好维护 → 再上生产”排序，均对应上面的实测证据。

### P0 · 影响可运行性与交付

1. **把 ERP 契约固化进仓库。**
   现状：只有一份数据 dump，没有 DDL、没有接口定义、没有服务账号创建方式；
   后果：任何人拿到仓库都跑不起来，且 `chip_supply_db` 表结构只能反推（本次由 `.local/schema_chip_supply.sql` 补）。
   建议：提交 `docs/erp-openapi.yaml` + 正式 DDL/迁移脚本 + 契约测试（用 `ops/local-dev/erp_mock` 作为 CI 里的契约实现），
   并把 `chip_supply_db.sql` 补成“DDL + 数据”。
2. **提供 `deploy/compose` 一键环境（ERP + OpenSandbox + 可视化 MCP）。**
   本次用本地替身跑通，证明“只缺这三个外部件”。建议用 docker compose 固化：
   `erp`（或 mock）、`opensandbox-server`、`analysis-mcp`、`mysql`、`agent`，每个带 healthcheck；
   `start_local_dev.ps1` 可作为无 Docker 场景的降级路径。
3. **可视化 MCP 改为可选依赖。**
   `create_unified_chart_tool()` 在集合为空时直接 raise，导致 `ANALYSIS_MCP_URL` 未配置时**整个后端起不来**。
   建议：返回 `(None, [])` 并在 prompt 中隐藏图表能力，仅在请求图表时给出“可视化服务未部署”的可读提示。
4. **统一脱离系统代理。**
   服务端到 ERP/MCP/模型的内网调用建议统一 `httpx.AsyncClient(trust_env=False)`（或用 `NO_PROXY` 强制），
   否则开发机装个 Clash 就会出现 502；本次即因此卡住 MCP 启动。
5. **模型标识与参数去硬编码。**
   `deepseek-flash` 出现在 `agent/config.py`、`platform/runtime.py`、`guardrails/config.yml` 三处，
   换供应商/换模型要改代码。建议统一到 `MAIN_MODEL_NAME / SUMMARY_MODEL_NAME / GUARD_MODEL_NAME` 环境变量，
   并与 Nacos 快照共用一套白名单。
6. **把本地沙箱正式化为“可插拔后端”。**
   本次新增的 `LocalSandboxBackend` 证明 `SandboxBackendProtocol` 抽象是够用的；
   建议把它纳入项目（而不是放在 `ops/`），加后端注册表（opensandbox/local/fs）、生产禁用断言、
   以及测试 fixture 显式固定后端，避免像本次这样被 `.env` 里的开关“污染”测试。

### P1 · 正确性与安全

7. **测试不得读取开发者 `.env`。**
   `test_agent_preparation`、`test_runtime_pool` 直接受 `.env`（沙箱后端/预热池参数）影响。
   建议加 `conftest.py` 统一设置关键环境变量，或在 CI 中显式覆盖。
8. **订单交期未落地。**
   实测订单 `expectedDeliveryDate=null`，但用户明确说了“两周内交付”，审批卡片也显示“预计交付 —”。
   建议：`order_create` 在用户给出交期时自动带 `expectedDeliveryDate`，响应里回显并做校验（不得早于 ERP 计算的最短交期）。
9. **“给出方案后创建采购单”这类复合指令存在行为抖动。**
   同一条 prompt 两次运行，一次直接进入 `order_create`（触发审批），一次只出方案不建单。
   建议：把“先方案后下单”固化为两阶段（方案 → 用户确认 → 建单），或在 orchestrator prompt 里明确“明确要求创建时必须调用 order_create”，
   并把该场景加入离线评测集（`evaluation/suites`）作为回归断言。
10. **ERP 侧幂等存储需要生命周期。**
    mock 用 `purchase_order.idempotency_key` 唯一索引实现；生产 ERP 需要明确幂等键 TTL/清理策略与查询接口，
    否则 `RECONCILIATION_REQUIRED` 会永远查不到结果。
11. **审批 UI 用 `window.prompt` 让用户手抄 decisionId**（`ChatWorkspace.vue: openEvidence`）。
    建议从当前会话/最近一次审批自动带出 decisionId，并提供“最近决策”下拉；手抄既影响体验也不利于审计。
12. **本地沙箱的安全边界要写清并强制。**
    无容器隔离、无网络隔离、无配额。建议再加一条启动横幅 WARN + 生产镜像/CI 断言（`APP_ENV=production` 时禁止该后端），
    并在 `Dockerfile`/`.dockerignore` 里排除 `ops/local-dev`。

### P2 · 工程化与可维护性

13. **修 6 个失败用例 + 2 个收集错误**（详见 §5.6）：文档表清单、schema 期望集、`test_logging` 隔离、
    补 `fixtures/chart_mcp_tools.json`、给 `src/test` 加 `__init__.py` 或改相对导入。
14. **README 的验证命令已失效**：`tests/test_auth.py`、`tests/test_mysql_storage.py`、`tests/test_mysql_integration.py`
    在仓库里并不存在（实际是 `src/test/...`）。文档中的路径与命令应纳入 CI 校验（`test_decision_docs` 已经在做类似检查，可扩展）。
15. **依赖分层。** `requirements.txt` 有 380+ 包（含 torch/transformers/spacy/chromadb/faiss 等），
    与本次跑通无关的占了绝大多数。建议拆 `requirements-runtime.txt` / `-eval.txt` / `-dev.txt`，
    镜像体积与安装时间能降一个量级（本次只用约 60 个包就跑通了全部业务路径）。
16. **把本地联调纳入 CI。** `ops/local-dev/start_local_dev.ps1` + 3 个 `verify_*.py` 已可直接当 smoke test：
    PR 流水线跑 “起服务 → e2e → 负例 → 重启一致性”，比纯单测更早发现契约与配置漂移。
17. **补 `/readyz` 分级就绪与关键指标**：MySQL / ERP / MCP / 沙箱各自的就绪度；
    已有 Prometheus 指标，建议再加“ERP 熔断状态”“claim 待协调数量”“SSE 首 token 时延”“沙箱准备耗时 P95”。
18. **结构化日志 + UTF-8 强制。** 日志与子进程统一 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`；
    生产建议 JSON 行日志，现有 `traceId` 已贯穿到决策证据，可直接做关联查询。
19. **记忆/技能持久化。** `/memories/`、`/persisted-skills/` 仍是 `InMemoryStore`，多副本/重启即丢；
    README 已提示，建议排期迁到 MySQL/Redis，与 checkpoint 一致的生命周期管理。
20. **评测闭环再补一层。** 现有离线评测（rule-contract / workflow-safety）覆盖硬约束与审批边界，
    建议增加“真实模型行为”维度（是否调用 `order_create`、是否正确拒绝超预算、是否解释分数），
    把本次观察到的行为抖动纳入回归。
21. **前端测试脚本跨平台化。** `npm test` 的通配符在 Windows 下不展开；建议改成一个小 runner
    （`node --test` + `fs.readdir` 递归收集）或引入 vitest，保证 CI 三平台一致。
22. **前端产物按需拆分。** 构建提示存在 >500kB 的 chunk；Markdown 渲染、图表预览等重组件建议 `defineAsyncComponent` 动态引入，
    首屏体积与首 token 体验都会更好。

---

## 7. 复现命令（TL;DR）

```powershell
# 1. 依赖与配置
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix frontend install
.\.venv\Scripts\python.exe ops\local-dev\bootstrap_env.py --api-key sk-xxxx
.\ops\local-dev\init_local_mysql.ps1 -MysqlHome "D:\Path\mysql-8.0.34-winx64"

# 2. 起全部服务
.\ops\local-dev\start_local_dev.ps1

# 3. 验收
$env:NO_PROXY = "localhost,127.0.0.1,::1"
.\.venv\Scripts\python.exe ops\local-dev\verify_local_e2e.py --username dev_demo_01
.\.venv\Scripts\python.exe ops\local-dev\verify_budget_guard.py
.\.venv\Scripts\python.exe ops\local-dev\verify_restart_persistence.py

# 4. 浏览器
#    打开 http://127.0.0.1:3000 → 注册 → 输入采购需求 → 审批卡片 → 确认建单 → 决策证据
```
