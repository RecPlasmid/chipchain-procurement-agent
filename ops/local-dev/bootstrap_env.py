"""生成/刷新本地联调用的 .env（幂等，可重复执行）。

只做本地开发配置：MySQL 指向本机独立实例（.local/mysql-data，端口 3307），
沙箱使用本地文件系统后端，ERP 指向 ops/local-dev/erp_mock。

用法：
    .venv\\Scripts\\python.exe ops\\local-dev\\bootstrap_env.py
    .venv\\Scripts\\python.exe ops\\local-dev\\bootstrap_env.py --api-key sk-xxx
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = """\
# 本地联调配置（由 ops/local-dev/bootstrap_env.py 生成，不入库）
# 真实部署请按 .env.example 逐项替换。

DEEPSEEK_API_KEY={api_key}
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
BOCHA_API_KEY=
SANDBOX_API_KEY=local-dev-sandbox
SANDBOX_DOMAIN=http://localhost:8080
# 本机没有 OpenSandbox 集群时使用本地文件系统沙箱（生产环境会被拒绝）
SANDBOX_BACKEND=local
SANDBOX_LOCAL_ROOT=.local/sandboxes
SANDBOX_PREWARM_TARGET=1
SANDBOX_PREWARM_CONCURRENCY=1
SANDBOX_PREWARM_REPLENISH=false
SANDBOX_HEALTH_CACHE_TTL_SECONDS=45

# 本地 ERP 兼容服务（ops/local-dev/erp_mock）
JAVA_API_BASE_URL=http://127.0.0.1:8082/api
JAVA_API_USERNAME=procurement_agent
JAVA_API_PASSWORD=procurement_agent_dev
MCP_HOST=127.0.0.1
MCP_PORT=8000
MCP_PATH=/mcp
ERP_MCP_URL=
ANALYSIS_MCP_URL=http://127.0.0.1:9000/mcp
MCP_GATEWAY_ENABLED=false

# MySQL：本机独立实例（.local/mysql-data，端口 3307）
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3307
MYSQL_USER=root
MYSQL_PASSWORD={mysql_password}
MYSQL_DATABASE=agent_db
MYSQL_CONNECT_TIMEOUT=5
MYSQL_AUTO_CREATE_DATABASE=true
DECISION_EVIDENCE_RETENTION_DAYS=90
ORDER_RECONCILIATION_MAX_ATTEMPTS=3
ORDER_RECONCILIATION_RETRY_IF_ABSENT=false
APP_CAPABILITY_BOOTSTRAP=
EVIDENCE_SECRET_FIELDS=
DECISION_DB_HOST=127.0.0.1
DECISION_DB_PORT=3307
DECISION_DB_USER=chipchain_mcp
DECISION_DB_PASSWORD={decision_password}
DECISION_DB_NAME=agent_db
MCP_INVOCATION_SIGNING_SECRET={signing_secret}

AUTH_COOKIE_SECURE=false
CORS_ORIGINS=http://127.0.0.1:3000,http://localhost:3000
APP_ENV=development
LOG_LEVEL=INFO
BACKEND_HOST=127.0.0.1
BACKEND_PORT=8090
FRONTEND_PORT=3000

AGENT_REQUEST_ROUTING_ENABLED=true
AGENT_REQUEST_ROUTER_LLM_ENABLED=true
AGENT_REQUEST_ROUTER_TIMEOUT_SECONDS=5
AGENT_BACKGROUND_PREPARE_ENABLED=true
AGENT_PREPARE_CONCURRENCY=2
AGENT_PREPARE_MAX_PENDING=32
AGENT_GRAPH_CACHE_ENABLED=true
AGENT_GRAPH_CACHE_MAX_USERS=32
AGENT_GRAPH_CACHE_IDLE_SECONDS=1800
AGENT_PROMPT_RELEASES_ENABLED=false

AI_PLATFORM_VM_ENABLED=false
NACOS_ENABLED=false
LANGFUSE_ENABLED=false
LLM_GATEWAY_ENABLED=false

# 本机系统代理（例如 Clash 127.0.0.1:7890）会把回环请求劫持成 502；
# httpx 不读取 Windows 的 ProxyOverride，这里显式声明回环直连。
NO_PROXY=localhost,127.0.0.1,::1
no_proxy=localhost,127.0.0.1,::1
"""


def existing(key: str) -> str | None:
    path = ROOT / ".env"
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip() or None
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-key", default=None, help="DeepSeek/OpenAI 兼容 API Key")
    parser.add_argument("--mysql-password", default=None)
    parser.add_argument("--decision-password", default=None)
    args = parser.parse_args()

    api_key = args.api_key or existing("DEEPSEEK_API_KEY") or ""
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY，请用 --api-key 指定")
    mysql_password = args.mysql_password or existing("MYSQL_PASSWORD") or "ChipChain#Dev2024"
    decision_password = (args.decision_password or existing("DECISION_DB_PASSWORD")
                         or "ChipChain#Mcp2024")
    signing = existing("MCP_INVOCATION_SIGNING_SECRET") or secrets.token_hex(32)

    (ROOT / ".env").write_text(TEMPLATE.format(
        api_key=api_key,
        mysql_password=mysql_password,
        decision_password=decision_password,
        signing_secret=signing,
    ), encoding="utf-8")
    print("wrote", ROOT / ".env")


if __name__ == "__main__":
    main()
