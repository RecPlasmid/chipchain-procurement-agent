"""本地开发用的芯链 ERP 兼容服务（chip_supply_db）。

仓库只带了 Java ERP 的调用方（MCP Server）和 `chip_supply_db.sql` 数据，没有 DDL
和 Java 实现。本服务按 MCP 工具实际调用的接口契约，用 FastAPI + MySQL 复刻这些
端点，使采购闭环可以在本机离线跑通：

    POST /api/auth/login                      服务账号换 token
    GET  /api/parts/search?name=              物料模糊搜索（procurement_compare 用）
    GET  /api/parts/page                      物料分页
    GET  /api/parts/supplier/{id}             供应商物料
    GET  /api/inventory/page                  库存分页（procurement_compare 用）
    GET  /api/inventory/warning               库存预警
    GET  /api/suppliers/search?name=          供应商搜索
    GET  /api/suppliers/get/{id}              供应商详情（含 credit_rating/status）
    POST /api/orders/create                   创建订单（Idempotency-Key 幂等）
    PUT  /api/orders/update/{id}              更新待审核订单
    GET  /api/orders/search-details           订单明细查询
    GET  /api/orders/idempotency/{key}        幂等状态查询（COMPLETED/PROCESSING/ABSENT）

服务端自己生成金额、创建人和系统字段，只接受“待审核”状态的新订单，符合
README 中“ERP 只允许 Agent 创建待审核订单”的约束。
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pymysql
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pymysql.cursors import DictCursor

# 复用项目 .env 的 MySQL 连接信息，避免脚本启动时漏传环境变量导致 500。
PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env", override=False, encoding="utf-8")

DB = dict(
    host=os.getenv("ERP_DB_HOST", os.getenv("MYSQL_HOST", "127.0.0.1")),
    port=int(os.getenv("ERP_DB_PORT", os.getenv("MYSQL_PORT", "3307"))),
    user=os.getenv("ERP_DB_USER", os.getenv("MYSQL_USER", "root")),
    password=os.getenv("ERP_DB_PASSWORD", os.getenv("MYSQL_PASSWORD", "")),
    database=os.getenv("ERP_DB_NAME", "chip_supply_db"),
    charset="utf8mb4",
    cursorclass=DictCursor,
    autocommit=True,
)

SERVICE_USERNAME = os.getenv("ERP_SERVICE_USERNAME", "procurement_agent")
SERVICE_PASSWORD = os.getenv("ERP_SERVICE_PASSWORD", "procurement_agent_dev")
TOKEN_TTL_SECONDS = int(os.getenv("ERP_TOKEN_TTL_SECONDS", "3600"))

STATUS_NAMES = {1: "待审核", 2: "已审核", 3: "已发货", 4: "已完成", 5: "已取消"}

app = FastAPI(title="ChipSupply ERP (local dev)", version="1.0.0")

_TOKEN = secrets.token_urlsafe(24)
_TOKEN_EXPIRES = 0.0


# --------------------------------------------------------------------------- #
# 基础设施
# --------------------------------------------------------------------------- #
def conn():
    return pymysql.connect(**DB)


def query(sql: str, params: tuple | None = None) -> list[dict]:
    with conn() as connection, connection.cursor() as cursor:
        cursor.execute(sql, params or ())
        return list(cursor.fetchall())


def execute(sql: str, params: tuple | None = None) -> int:
    with conn() as connection, connection.cursor() as cursor:
        cursor.execute(sql, params or ())
        return cursor.lastrowid


def ok(data: Any = None, message: str = "success") -> dict:
    return {"code": 200, "message": message, "data": data}


def fail(code: int, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, "data": None}, status_code=200)


def iso(value: Any):
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d %H:%M:%S") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def camel(row: dict, mapping: dict[str, str]) -> dict:
    return {api: iso(row.get(column)) for column, api in mapping.items()}


PART_FIELDS = {
    "id": "id",
    "part_code": "partCode",
    "name": "name",
    "model": "model",
    "specification": "specification",
    "unit": "unit",
    "supplier_id": "supplierId",
    "category": "category",
    "purchase_price": "purchasePrice",
    "stock_warning_value": "stockWarningValue",
    "manufacturer": "manufacturer",
    "manufacturer_part_number": "manufacturerPartNumber",
    "package_type": "packageType",
    "temperature_grade": "temperatureGrade",
    "min_order_quantity": "minOrderQuantity",
    "lead_time_days": "leadTimeDays",
    "suggested_retail_price": "suggestedRetailPrice",
    "description": "description",
}
PART_COLUMNS = ", ".join(f"`{column}`" for column in PART_FIELDS)
SUPPLIER_FIELDS = {
    "id": "id",
    "supplier_code": "supplierCode",
    "name": "name",
    "contact_person": "contactPerson",
    "phone": "phone",
    "email": "email",
    "address": "address",
    "credit_rating": "creditRating",
    "status": "status",
}
INVENTORY_FIELDS = {
    "id": "id",
    "part_id": "partId",
    "current_quantity": "currentQuantity",
    "safety_stock": "safetyStock",
    "warehouse_location": "warehouseLocation",
    "last_inbound_time": "lastInboundTime",
}
ORDER_FIELDS = {
    "id": "id",
    "order_number": "orderNumber",
    "total_amount": "totalAmount",
    "status": "status",
    "order_time": "orderTime",
    "expected_delivery_date": "expectedDeliveryDate",
    "actual_delivery_date": "actualDeliveryDate",
    "created_by": "createdBy",
    "remark": "remark",
    "create_time": "createTime",
}
DETAIL_FIELDS = {
    "id": "id",
    "order_id": "orderId",
    "part_id": "partId",
    "quantity": "quantity",
    "unit_price": "unitPrice",
    "remark": "remark",
}


def part_out(row: dict) -> dict:
    return camel(row, PART_FIELDS)


def supplier_out(row: dict) -> dict:
    return camel(row, SUPPLIER_FIELDS)


def inventory_out(row: dict) -> dict:
    """库存行附带物料基本信息，便于 Agent 一次看清库存与物料。"""
    payload = camel(row, INVENTORY_FIELDS)
    payload.update({
        "partCode": row.get("part_code"),
        "partName": row.get("part_name"),
        "model": row.get("model"),
        "safetyStockWarning": row.get("current_quantity", 0) < row.get("safety_stock", 0),
    })
    return payload


def order_out(row: dict) -> dict:
    payload = camel(row, ORDER_FIELDS)
    payload["statusName"] = STATUS_NAMES.get(row.get("status"), "未知")
    return payload


def order_with_detail(order_id: int) -> dict | None:
    rows = query(
        "SELECT * FROM purchase_order WHERE id=%s", (order_id,)
    )
    if not rows:
        return None
    payload = order_out(rows[0])
    details = query("SELECT * FROM order_detail WHERE order_id=%s ORDER BY id", (order_id,))
    payload["orderDetail"] = [camel(item, DETAIL_FIELDS) for item in details]
    return payload


# --------------------------------------------------------------------------- #
# 鉴权
# --------------------------------------------------------------------------- #
def require_token(authorization: str | None) -> None:
    global _TOKEN_EXPIRES
    if time.monotonic() > _TOKEN_EXPIRES:
        raise HTTPException(status_code=401, detail="token expired")
    expected = f"Bearer {_TOKEN}"
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.post("/api/auth/login")
async def login(payload: dict):
    global _TOKEN, _TOKEN_EXPIRES
    username = str(payload.get("username") or "").strip().lower()
    password = str(payload.get("password") or "")
    if username != SERVICE_USERNAME or not secrets.compare_digest(password, SERVICE_PASSWORD):
        return {"code": 401, "message": "用户名或密码错误", "data": None}
    _TOKEN = secrets.token_urlsafe(24)
    _TOKEN_EXPIRES = time.monotonic() + TOKEN_TTL_SECONDS
    return ok({"token": _TOKEN, "tokenType": "Bearer", "expiresIn": TOKEN_TTL_SECONDS,
               "username": SERVICE_USERNAME, "role": "agent"})


@app.get("/health")
async def health():
    try:
        query("SELECT 1")
        database = "up"
    except Exception as exc:  # pragma: no cover - 仅用于本地巡检
        database = f"down: {exc}"
    return {"status": "healthy" if database == "up" else "degraded", "database": database}


# --------------------------------------------------------------------------- #
# 物料
# --------------------------------------------------------------------------- #
@app.get("/api/parts/search")
async def parts_search(name: str = Query(""), authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query(
        f"SELECT {PART_COLUMNS} FROM part WHERE name LIKE %s OR model LIKE %s OR part_code LIKE %s "
        "ORDER BY purchase_price ASC, id ASC",
        (f"%{name}%", f"%{name}%", f"%{name}%"),
    )
    return ok([part_out(row) for row in rows])


@app.get("/api/parts/page")
async def parts_page(
    current: int = 1, size: int = 10, name: str | None = None,
    category: str | None = None, supplierId: int | None = None,
    authorization: str | None = Header(default=None),
):
    require_token(authorization)
    clauses, params = ["1=1"], []
    if name:
        clauses.append("(name LIKE %s OR model LIKE %s)")
        params += [f"%{name}%", f"%{name}%"]
    if category:
        clauses.append("category = %s")
        params.append(category)
    if supplierId is not None:
        clauses.append("supplier_id = %s")
        params.append(supplierId)
    where = " AND ".join(clauses)
    total = query(f"SELECT COUNT(*) AS c FROM part WHERE {where}", tuple(params))[0]["c"]
    rows = query(
        f"SELECT {PART_COLUMNS} FROM part WHERE {where} ORDER BY id LIMIT %s OFFSET %s",
        tuple(params) + (int(size), int((current - 1) * size)),
    )
    return ok({"records": [part_out(row) for row in rows], "total": total,
               "current": current, "size": size})


@app.get("/api/parts/supplier/{supplier_id}")
async def parts_by_supplier(supplier_id: int, authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query(f"SELECT {PART_COLUMNS} FROM part WHERE supplier_id=%s ORDER BY id", (supplier_id,))
    return ok([part_out(row) for row in rows])


# --------------------------------------------------------------------------- #
# 库存
# --------------------------------------------------------------------------- #
INVENTORY_SELECT = (
    "SELECT i.*, p.part_code, p.name AS part_name, p.model "
    "FROM inventory i LEFT JOIN part p ON p.id = i.part_id "
)


@app.get("/api/inventory/page")
async def inventory_page(
    current: int = 1, size: int = 20, partName: str | None = None,
    warehouseLocation: str | None = None, authorization: str | None = Header(default=None),
):
    require_token(authorization)
    clauses, params = ["1=1"], []
    if partName:
        clauses.append("(p.name LIKE %s OR p.model LIKE %s)")
        params += [f"%{partName}%", f"%{partName}%"]
    if warehouseLocation:
        clauses.append("i.warehouse_location LIKE %s")
        params.append(f"%{warehouseLocation}%")
    where = " AND ".join(clauses)
    total = query(
        f"SELECT COUNT(*) AS c FROM inventory i LEFT JOIN part p ON p.id=i.part_id WHERE {where}",
        tuple(params),
    )[0]["c"]
    rows = query(
        f"{INVENTORY_SELECT} WHERE {where} ORDER BY i.id LIMIT %s OFFSET %s",
        tuple(params) + (int(size), int((current - 1) * size)),
    )
    return ok({"records": [inventory_out(row) for row in rows], "total": total,
               "current": current, "size": size})


@app.get("/api/inventory/warning")
async def inventory_warning(authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query(f"{INVENTORY_SELECT} WHERE i.current_quantity < i.safety_stock ORDER BY i.id")
    return ok([inventory_out(row) for row in rows])


# --------------------------------------------------------------------------- #
# 供应商
# --------------------------------------------------------------------------- #
@app.get("/api/suppliers/search")
async def suppliers_search(name: str = Query(""), authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query("SELECT * FROM supplier WHERE name LIKE %s ORDER BY id", (f"%{name}%",))
    return ok([supplier_out(row) for row in rows])


@app.get("/api/suppliers/get/{supplier_id}")
async def suppliers_get(supplier_id: int, authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query("SELECT * FROM supplier WHERE id=%s", (supplier_id,))
    if not rows:
        return fail(404, "供应商不存在")
    return ok(supplier_out(rows[0]))


# --------------------------------------------------------------------------- #
# 订单
# --------------------------------------------------------------------------- #
SERVER_OWNED_FIELDS = {"totalAmount", "status", "createdBy", "createTime", "orderTime",
                       "updateTime", "id", "statusName"}


def _decimal(value) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
        return parsed if parsed > 0 and parsed.as_tuple().exponent >= -2 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


@app.post("/api/orders/create")
async def orders_create(
    payload: dict,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    trace_id: str | None = Header(default=None, alias="X-Trace-Id"),
    request_id: str | None = Header(default=None, alias="X-Request-Id"),
    authorization: str | None = Header(default=None),
):
    require_token(authorization)
    if not idempotency_key:
        return fail(400, "缺少 Idempotency-Key")
    if not trace_id:
        trace_id = "ERP-" + secrets.token_hex(8).upper()

    def respond(data, replayed: bool):
        return JSONResponse(
            ok(data),
            headers={
                "X-Trace-Id": trace_id,
                "X-ERP-Audit-Ref": request_id or "ERP-AUD-" + hashlib.sha256(
                    idempotency_key.encode()).hexdigest()[:32].upper(),
                "Idempotency-Replayed": "true" if replayed else "false",
            },
        )

    existing = query("SELECT * FROM purchase_order WHERE idempotency_key=%s", (idempotency_key,))
    if existing:
        return respond(order_with_detail(existing[0]["id"]), True)

    forged = SERVER_OWNED_FIELDS & set(payload)
    if forged:
        return fail(400, f"服务端字段不允许由调用方写入：{sorted(forged)}")
    order_number = str(payload.get("orderNumber") or "").strip()
    if not order_number:
        return fail(400, "orderNumber 必填")
    detail = payload.get("orderDetail")
    if not isinstance(detail, list) or not detail:
        return fail(400, "orderDetail 至少包含一项明细")
    allowed = {"partId", "quantity", "unitPrice", "remark"}
    total = Decimal("0")
    normalized = []
    for item in detail:
        if not isinstance(item, dict) or set(item) - allowed:
            return fail(400, "订单明细只允许 partId、quantity、unitPrice、remark 字段")
        part_id, quantity = item.get("partId"), item.get("quantity")
        price = _decimal(item.get("unitPrice"))
        if not isinstance(part_id, int) or not isinstance(quantity, int) or quantity <= 0 or price is None:
            return fail(400, "订单明细必须包含有效的 partId、正整数 quantity 和正数 unitPrice")
        if not query("SELECT id FROM part WHERE id=%s", (part_id,)):
            return fail(400, f"物料不存在：{part_id}")
        total += price * quantity
        normalized.append((part_id, quantity, price, item.get("remark")))
    if query("SELECT id FROM purchase_order WHERE order_number=%s", (order_number,)):
        return fail(409, "订单编号已存在")

    now = datetime.now()
    expected = payload.get("expectedDeliveryDate")
    order_id = execute(
        "INSERT INTO purchase_order (order_number, total_amount, status, order_time, "
        "expected_delivery_date, created_by, remark, create_time, idempotency_key) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (order_number, total, 1, now, expected, 2, payload.get("remark"), now, idempotency_key),
    )
    for part_id, quantity, price, remark in normalized:
        execute(
            "INSERT INTO order_detail (order_id, part_id, quantity, unit_price, remark, create_time) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (order_id, part_id, quantity, price, remark, now),
        )
    return respond(order_with_detail(order_id), False)


@app.put("/api/orders/update/{order_id}")
async def orders_update(
    order_id: int, payload: dict, authorization: str | None = Header(default=None),
):
    require_token(authorization)
    rows = query("SELECT * FROM purchase_order WHERE id=%s", (order_id,))
    if not rows:
        return fail(404, "订单不存在")
    if rows[0]["status"] != 1:
        return fail(409, "仅待审核订单允许 Agent 修改")
    if SERVER_OWNED_FIELDS & set(payload):
        return fail(400, "服务端字段不允许由调用方修改")
    if "expectedDeliveryDate" in payload:
        execute("UPDATE purchase_order SET expected_delivery_date=%s WHERE id=%s",
                (payload["expectedDeliveryDate"], order_id))
    if "remark" in payload:
        execute("UPDATE purchase_order SET remark=%s WHERE id=%s", (payload["remark"], order_id))
    if "orderDetail" in payload:
        detail = payload["orderDetail"]
        if not isinstance(detail, list) or not detail:
            return fail(400, "orderDetail 至少包含一项明细")
        allowed = {"partId", "quantity", "unitPrice", "remark"}
        total = Decimal("0")
        staged = []
        for item in detail:
            if not isinstance(item, dict) or set(item) - allowed:
                return fail(400, "订单明细只允许 partId、quantity、unitPrice、remark 字段")
            price = _decimal(item.get("unitPrice"))
            if not isinstance(item.get("partId"), int) or not isinstance(item.get("quantity"), int) \
                    or item["quantity"] <= 0 or price is None:
                return fail(400, "订单明细必须包含有效的 partId、正整数 quantity 和正数 unitPrice")
            total += price * item["quantity"]
            staged.append((item["partId"], item["quantity"], price, item.get("remark")))
        execute("DELETE FROM order_detail WHERE order_id=%s", (order_id,))
        for part_id, quantity, price, remark in staged:
            execute(
                "INSERT INTO order_detail (order_id, part_id, quantity, unit_price, remark, create_time) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (order_id, part_id, quantity, price, remark, datetime.now()),
            )
        execute("UPDATE purchase_order SET total_amount=%s WHERE id=%s", (total, order_id))
    return ok(order_with_detail(order_id))


@app.get("/api/orders/idempotency/{key}")
async def orders_idempotency(key: str, authorization: str | None = Header(default=None)):
    require_token(authorization)
    rows = query("SELECT * FROM purchase_order WHERE idempotency_key=%s", (key,))
    if rows:
        return ok({"status": "COMPLETED", "order": order_with_detail(rows[0]["id"])})
    return ok({"status": "ABSENT", "order": None})


@app.get("/api/orders/search-details")
async def orders_search_details(
    partName: str | None = None, startDate: str | None = None, endDate: str | None = None,
    authorization: str | None = Header(default=None),
):
    require_token(authorization)
    clauses, params = ["1=1"], []
    if partName:
        clauses.append("p.name LIKE %s")
        params.append(f"%{partName}%")
    if startDate:
        clauses.append("o.order_time >= %s")
        params.append(startDate)
    if endDate:
        clauses.append("o.order_time <= %s")
        params.append(f"{endDate} 23:59:59")
    rows = query(
        "SELECT d.*, o.order_number, o.status, o.order_time, o.expected_delivery_date, "
        f"{PART_COLUMNS.replace('`id`', 'p.`id`')}, s.id AS s_id, s.name AS s_name, "
        "s.credit_rating AS s_credit_rating, s.status AS s_status "
        "FROM order_detail d "
        "JOIN purchase_order o ON o.id = d.order_id "
        "LEFT JOIN part p ON p.id = d.part_id "
        "LEFT JOIN supplier s ON s.id = p.supplier_id "
        f"WHERE {' AND '.join(clauses)} ORDER BY o.order_time DESC, d.id DESC LIMIT 500",
        tuple(params),
    )
    payload = []
    for row in rows:
        payload.append({
            **camel(row, DETAIL_FIELDS),
            "orderNumber": row.get("order_number"),
            "status": row.get("status"),
            "statusName": STATUS_NAMES.get(row.get("status")),
            "orderTime": iso(row.get("order_time")),
            "expectedDeliveryDate": iso(row.get("expected_delivery_date")),
            "partDetail": part_out(row),
            "supplier": {
                "id": row.get("s_id"), "name": row.get("s_name"),
                "creditRating": row.get("s_credit_rating"), "status": row.get("s_status"),
            },
        })
    return ok(payload)


@app.get("/api/orders/page")
async def orders_page(
    current: int = 1, size: int = 10, authorization: str | None = Header(default=None),
):
    require_token(authorization)
    total = query("SELECT COUNT(*) AS c FROM purchase_order")[0]["c"]
    rows = query(
        "SELECT * FROM purchase_order ORDER BY id DESC LIMIT %s OFFSET %s",
        (int(size), int((current - 1) * size)),
    )
    return ok({"records": [order_out(row) for row in rows], "total": total,
               "current": current, "size": size})


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(app, host=os.getenv("ERP_DB_BIND", "127.0.0.1"),
                port=int(os.getenv("ERP_PORT", "8082")))
