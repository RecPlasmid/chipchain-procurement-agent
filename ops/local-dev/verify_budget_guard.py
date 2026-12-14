"""预算不足反例：确认没有合格候选时不进入 order_create，并给出最低可行预算。"""
import json
import sys

import httpx

BASE = "http://127.0.0.1:8090"
PROMPT = "帮我采购500片六轴惯性传感器，预算4000元，要求两周内交付。先给出比价方案。"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

c = httpx.Client(base_url=BASE, timeout=httpx.Timeout(connect=10, read=600, write=30, pool=10),
                 headers={"X-Requested-With": "DeepAgent"})
r = c.post("/api/auth/login", json={"username": "dev_procurement_03", "password": "LocalDev#2026"})
print("login", r.status_code)

tools = []
compare_result = None
interrupt = None
content = ""
with c.stream("POST", "/api/chat/stream", json={"message": PROMPT}) as resp:
    for line in resp.iter_lines():
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        kind = event.get("type")
        if kind == "tool_start":
            tools.append(event.get("tool_name") or event.get("name"))
        elif kind == "tool_result":
            name = event.get("tool_name") or event.get("name")
            raw = event.get("result") or event.get("text") or ""
            if name == "procurement_compare":
                compare_result = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        elif kind == "token":
            content += event.get("content") or ""
        elif kind == "interrupt":
            interrupt = event
        elif kind == "done":
            break

print("tools:", tools)
print("interrupt:", (interrupt or {}).get("interrupt_type", "无"))
print("content:", content[:600])
if compare_result:
    data = json.loads(compare_result)
    print("recommendedPartId:", data.get("recommendedPartId"))
    print("minimumFeasibleBudget:", data.get("minimumFeasibleBudget"))
    for item in data.get("candidates", []):
        print(f"  part {item['partId']} total={item['totalAmount']} eligible={item['eligible']} "
              f"reasons={item['rejectedReasons']}")
    ok = (data.get("recommendedPartId") is None
          and data.get("minimumFeasibleBudget") == 7900.0
          and "order_create" not in tools)
    print("PASS" if ok else "FAIL", "预算不足分支")
    sys.exit(0 if ok else 1)
print("FAIL 未拿到 procurement_compare 结果")
sys.exit(1)
