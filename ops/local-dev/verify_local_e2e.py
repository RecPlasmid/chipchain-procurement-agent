"""本地端到端验收：注册登录 → 输入护栏 → 轻量问答 → 采购闭环 → 决策证据。

前置服务（见 ops/local-dev/README.md）：
    ERP mock 8082 → 可视化 MCP 9000 → ERP MCP 8000 → start_web.py（8090/3000）

用法：
    .venv\\Scripts\\python.exe ops\\local-dev\\verify_local_e2e.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = ROOT / ".local" / "logs"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PROCUREMENT_PROMPT = (
    "帮我采购500片六轴惯性传感器，预算9000元，要求两周内交付。先核验库存和供应商，给出方案后创建采购单。"
)


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Session:
    def __init__(self, base_url: str, timeout: float):
        self.client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(connect=10, read=timeout, write=30, pool=10),
            headers={"X-Requested-With": "DeepAgent"},
        )
        self.transcript: list[dict] = []

    def close(self):
        self.client.close()

    # ---------------- 账号 ----------------
    def ensure_account(self, username: str, password: str) -> str:
        response = self.client.post("/api/auth/register",
                                    json={"username": username, "password": password})
        if response.status_code == 201:
            log(f"注册成功：{username}")
        elif response.status_code in (400, 409):
            log(f"账号已存在，改为登录：{username}（{response.text[:120]}）")
            response = self.client.post("/api/auth/login",
                                        json={"username": username, "password": password})
            assert response.status_code == 200, response.text
            log("登录成功")
        else:
            raise AssertionError(f"注册失败 {response.status_code}: {response.text[:300]}")
        me = self.client.get("/api/auth/me")
        assert me.status_code == 200, me.text
        return me.json()["user"]["username"]

    # ---------------- 流式对话 ----------------
    def stream(self, path: str, payload: dict, *, label: str, stop_on_interrupt=True,
               max_seconds: float = 420) -> dict:
        events: list[dict] = []
        result = {"events": events, "interrupt": None, "done": None, "thread_id": None,
                  "tool_calls": [], "tool_results": [], "content": ""}
        started = time.monotonic()
        with self.client.stream("POST", path, json=payload) as response:
            if response.status_code != 200:
                body = response.read().decode("utf-8", errors="replace")
                raise AssertionError(f"{label} 失败 {response.status_code}: {body[:400]}")
            for line in response.iter_lines():
                if time.monotonic() - started > max_seconds:
                    raise AssertionError(f"{label} 超时（{max_seconds}s）")
                if not line or not line.startswith("data: "):
                    continue
                try:
                    event = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                events.append(event)
                kind = event.get("type")
                if kind == "session":
                    result["thread_id"] = event.get("thread_id")
                    log(f"  会话：{result['thread_id']}")
                elif kind == "progress":
                    log(f"  进度：{event.get('stage')}")
                elif kind == "prompt_version":
                    log(f"  提示词版本：{event.get('version')}")
                elif kind == "token":
                    result["content"] += event.get("content") or ""
                elif kind == "tool_start":
                    result["tool_calls"].append(event.get("tool_name") or event.get("name"))
                    log(f"  工具调用：{event.get('tool_name') or event.get('name')}")
                elif kind == "tool_result":
                    name = event.get("tool_name") or event.get("name")
                    raw = event.get("result") or event.get("text") or ""
                    if not isinstance(raw, str):
                        raw = json.dumps(raw, ensure_ascii=False, default=str)
                    result["tool_results"].append({"name": name, "result": raw})
                    log(f"  工具结果：{name} → {raw[:240]}")
                elif kind == "interrupt":
                    result["interrupt"] = event
                    log(f"  中断：{event.get('interrupt_type')}")
                    if stop_on_interrupt:
                        break
                elif kind == "error":
                    log(f"  错误事件：{json.dumps(event, ensure_ascii=False)[:300]}")
                elif kind == "done":
                    result["done"] = event
                    log(f"  完成：interrupted={event.get('interrupted')}")
                    if stop_on_interrupt and event.get("interrupted"):
                        break
        if result["thread_id"] is None:
            result["thread_id"] = self.last_thread
        else:
            self.last_thread = result["thread_id"]
        self.transcript.append({"label": label, "payload": payload, "result": {
            k: v for k, v in result.items() if k != "events"
        }, "event_types": [event.get("type") for event in events]})
        return result

    last_thread: str | None = None


def summarize_decision(decision: dict) -> str:
    result = decision.get("result") or {}
    candidates = result.get("candidates") or []
    lines = [f"决策 {decision.get('decisionId')} 规则 {decision.get('policyVersion')}"]
    lines.append(f"推荐 partId={result.get('recommendedPartId')} "
                 f"supplierId={result.get('recommendedSupplierId')} "
                 f"最低可行预算={result.get('minimumFeasibleBudget')}")
    for item in candidates:
        lines.append(f"  - {item.get('partName')}#{item.get('partId')} 供应商{item.get('supplierId')} "
                     f"单价{item.get('unitPrice')} 总价{item.get('totalAmount')} "
                     f"MOQ{item.get('minOrderQuantity')} 交期{item.get('leadTimeDays')} "
                     f"评分{item.get('totalScore')} 合格={item.get('eligible')} "
                     f"{item.get('rejectedReasons') or ''}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8090")
    parser.add_argument("--username", default="dev_procurement_01")
    parser.add_argument("--password", default="LocalDev#2026")
    parser.add_argument("--skip-chat", action="store_true", help="只验证采购闭环，跳过问候")
    parser.add_argument("--read-timeout", type=float, default=600)
    args = parser.parse_args()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    session = Session(args.base_url, args.read_timeout)
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        checks.append((name, bool(condition), detail))
        log(f"{'PASS' if condition else 'FAIL'} {name} {detail}")

    try:
        log("== 1. 账号 ==")
        username = session.ensure_account(args.username, args.password)
        check("注册/登录", username == args.username, username)

        if not args.skip_chat:
            log("== 2. 问候（输入护栏 + 轻量路径） ==")
            greeting = session.stream("/api/chat/stream", {"message": "你好"}, label="greeting")
            check("问候直出", "你好" in greeting["content"], greeting["content"][:60])

        log("== 3. 采购闭环（沙箱路径 + 比价） ==")
        loop = session.stream("/api/chat/stream", {"message": PROCUREMENT_PROMPT},
                              label="procurement")
        interrupt = loop["interrupt"]
        check("触发人工审批中断", bool(interrupt), (interrupt or {}).get("interrupt_type", "无"))
        actions = (interrupt or {}).get("action_requests") or []
        check("审批请求包含 order_create",
              any((action.get("name") == "order_create") for action in actions),
              json.dumps([action.get("name") for action in actions], ensure_ascii=False))
        check("比价工具已调用", any(name and name.startswith("procurement_compare")
                                for name in loop["tool_calls"]), json.dumps(loop["tool_calls"], ensure_ascii=False))

        thread_id = loop["thread_id"]
        if interrupt and actions:
            log("== 4. 批准并创建订单 ==")
            approval = session.stream(
                f"/api/chat/{thread_id}/resume",
                {"resume": {"decisions": [{"type": "approve"} for _ in actions]}},
                label="approve", stop_on_interrupt=False,
            )
            created = [item for item in approval["tool_results"]
                       if item["name"] == "order_create"]
            check("订单工具返回", bool(created), (created[0]["result"][:160] if created else "无"))

            def created_order_ok(raw: str) -> bool:
                try:
                    payload = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    return False
                return isinstance(payload, dict) and isinstance(payload.get("id"), int) \
                    and not payload.get("error")

            check("订单创建成功",
                  bool(created) and created_order_ok(created[0]["result"]),
                  (created[0]["result"][:200] if created else "无"))
            check("最终答复", bool(approval["content"].strip()), approval["content"][:120])

        log("== 5. 决策证据 API ==")
        listing = session.client.get("/api/decisions", params={"page": 1, "size": 20})
        check("证据列表", listing.status_code == 200, listing.text[:160])
        items = listing.json().get("items", []) if listing.status_code == 200 else []
        check("至少一条决策", bool(items), f"{len(items)} 条")
        if items:
            decision_id = items[0]["decisionId"]
            detail = session.client.get(f"/api/decisions/{decision_id}")
            check("证据详情", detail.status_code == 200, detail.text[:160])
            if detail.status_code == 200:
                body = detail.json()
                decision = body.get("decision") or {}
                print(summarize_decision(decision))
                check("证据含推荐与候选", bool((decision.get("result") or {}).get("candidates")),
                      f"candidates={len((decision.get('result') or {}).get('candidates') or [])}")
            lifecycle = session.client.get(f"/api/decisions/{decision_id}/lifecycle")
            check("生命周期事件", lifecycle.status_code == 200, lifecycle.text[:200])
            if lifecycle.status_code == 200:
                types = [event.get("eventType") for event in lifecycle.json().get("lifecycle", [])]
                log(f"  事件：{types}")
                check("审批事件落库", "APPROVED" in types, json.dumps(types, ensure_ascii=False))
                check("ERP 派发事件落库", "ERP_DISPATCHED" in types, "")
            policies = session.client.get("/api/decisions/policies")
            if policies.status_code == 200 and policies.json().get("items"):
                version = policies.json()["items"][0]["version"]
                replay = session.client.post(f"/api/decisions/{decision_id}/replay",
                                             json={"policyVersion": version})
                check("策略回放", replay.status_code == 200, replay.text[:200])
                if replay.status_code == 200:
                    check("回放标记为模拟", replay.json().get("manifest", {}).get("simulation") is True,
                          str(replay.json().get("diff"))[:160])
            export = session.client.get(f"/api/decisions/{decision_id}/export")
            check("证据导出", export.status_code == 200, export.text[:120])
    finally:
        session.close()
        (LOG_DIR / "e2e-transcript.json").write_text(
            json.dumps(session.transcript, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")

    failed = [name for name, ok, _ in checks if not ok]
    log(f"== 结果：{len(checks) - len(failed)}/{len(checks)} 通过 ==")
    if failed:
        log("失败项：" + "；".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
