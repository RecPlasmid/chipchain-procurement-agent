"""重启后一致性检查：历史决策证据、审批事件、订单与登录会话是否仍可用。"""
import sys

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

c = httpx.Client(base_url="http://127.0.0.1:8090", timeout=30,
                 headers={"X-Requested-With": "DeepAgent"})
r = c.post("/api/auth/login", json={"username": "dev_procurement_03", "password": "LocalDev#2026"})
print("login:", r.status_code)
items = c.get("/api/decisions", params={"page": 1, "size": 10}).json()["items"]
print("决策条数:", len(items))
ok = True
succeeded = 0
for item in items:
    did = item["decisionId"]
    detail = c.get(f"/api/decisions/{did}")
    lifecycle = c.get(f"/api/decisions/{did}/lifecycle")
    events = [e["eventType"] for e in lifecycle.json().get("lifecycle", [])] if lifecycle.status_code == 200 else []
    decision = (detail.json().get("decision") or {}) if detail.status_code == 200 else {}
    result = decision.get("result") or {}
    print(f"{did} detail={detail.status_code} events={events} "
          f"recommended={result.get('recommendedPartId')}")
    if "SUCCEEDED" in events:
        succeeded += 1
        ok = ok and "ERP_DISPATCHED" in events and "APPROVED" in events
    else:
        # 未下单的决策（例如预算不足）只应有 CREATED，且不得出现审批/派发事件
        ok = ok and "APPROVED" not in events and "ERP_DISPATCHED" not in events
    ok = ok and detail.status_code == 200 and bool(result)
print(f"已成功下单的决策：{succeeded}")
ok = ok and succeeded >= 2
print("PASS 重启后证据链完整" if ok else "FAIL 证据链缺失")
sys.exit(0 if ok else 1)
