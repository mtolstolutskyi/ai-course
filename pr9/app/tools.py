import json
import logging
import re
import time
from dataclasses import dataclass, field

import jsonschema

from shop import service

log = logging.getLogger("tools")

ORDER_ID = {"type": "string", "pattern": r"^\d{5}$", "description": "номер замовлення, 5 цифр, наприклад 10458"}
SKU = {"type": "string", "pattern": r"^[A-Z0-9-]{2,20}$", "description": "артикул товару з результату search_products, наприклад ORN-X2"}


@dataclass
class Context:
    customer_id: str
    done: set = field(default_factory=set)


@dataclass
class ToolResult:
    status: str
    content: dict | list | str | None = None
    reason: str | None = None
    arguments: dict | None = None


def _order_view(order: dict) -> dict:
    delivery = order.get("delivery") or {}
    return {
        "order_id": order["order_id"],
        "created_at": order["created_at"],
        "status": order["status_label"],
        "total": order["total"],
        "items": [{"sku": i["sku"], "name": i["name"], "quantity": i["quantity"], "price": i["price"]}
                  for i in order["items"]],
        "delivery": {k: delivery.get(k) for k in ("method", "carrier", "city", "point", "tracking",
                                                  "delivered_at", "cost") if delivery.get(k)},
    }


def _own_order(order_id: str, ctx: Context) -> dict:
    order = service.get_order(order_id)
    if order["customer_id"] != ctx.customer_id:
        raise service.NotFound(f"замовлення {order_id} не знайдено серед замовлень клієнта")
    return order


def list_my_orders(ctx: Context) -> list[dict]:
    return [{"order_id": o["order_id"], "created_at": o["created_at"], "status": o["status_label"],
             "total": o["total"]} for o in service.list_orders(ctx.customer_id)]


def get_order(ctx: Context, order_id: str) -> dict:
    return _order_view(_own_order(order_id, ctx))


def search_products(ctx: Context, query: str, max_price: float | None = None) -> list[dict]:
    return service.search_products(query=query, max_price=max_price, limit=5)


def get_product(ctx: Context, sku: str) -> dict:
    p = service.get_product(sku)
    return {"sku": p["sku"], "name": p["name"], "category": p["category"], "price": p["price"],
            "warranty_months": p["warranty_months"], "returnable_if_quality_ok": p["returnable"],
            "bulky": p["bulky"], "description": p["description"]}


def get_stock(ctx: Context, sku: str) -> dict:
    return service.get_stock(sku)


def delivery_quote(ctx: Context, city: str, method: str, items: list[dict]) -> dict:
    return service.delivery_quote(city, method, items)


def create_return(ctx: Context, order_id: str, sku: str, reason: str, quantity: int = 1, comment: str = "") -> dict:
    _own_order(order_id, ctx)
    key = ("create_return", order_id, sku)
    if key in ctx.done:
        raise service.PolicyViolation("заявку на цей товар у цьому питанні вже створено, повторна не потрібна")
    record = service.create_return(order_id, sku, reason, quantity, comment[:300])
    ctx.done.add(key)
    return {k: record[k] for k in ("return_id", "order_id", "sku", "quantity", "reason", "status", "next_steps")}


def list_my_returns(ctx: Context, order_id: str) -> list[dict]:
    _own_order(order_id, ctx)
    return [{k: r[k] for k in ("return_id", "order_id", "sku", "quantity", "reason", "status", "created_at")}
            for r in service.list_returns(order_id)]


def cancel_order(ctx: Context, order_id: str) -> dict:
    _own_order(order_id, ctx)
    key = ("cancel_order", order_id)
    if key in ctx.done:
        raise service.PolicyViolation("замовлення вже скасовано в цьому зверненні")
    order = service.cancel_order(order_id)
    ctx.done.add(key)
    return {"order_id": order["order_id"], "status": order.get("status_label") or order.get("status")}


TOOLS = {
    "list_my_orders": (list_my_orders, "Список замовлень клієнта, який увійшов: номер, дата, статус, сума. "
                       "Викликай, коли клієнт питає про свої замовлення без номера.", {}, []),
    "get_order": (get_order, "Стан і склад одного замовлення клієнта: статус, позиції, доставка, номер відправлення.",
                  {"order_id": ORDER_ID}, ["order_id"]),
    "search_products": (search_products, "Пошук товару в каталозі за словами з назви (наприклад «Альтаїр AX3»). "
                        "Повертає артикул, назву, ціну. Артикул потрібен для інших інструментів.",
                        {"query": {"type": "string", "minLength": 2, "maxLength": 80},
                         "max_price": {"type": "number", "minimum": 0}}, ["query"]),
    "get_product": (get_product, "Картка товару за артикулом: ціна, гарантія, чи повертається товар належної якості, опис.",
                    {"sku": SKU}, ["sku"]),
    "get_stock": (get_stock, "Наявність товару на складі за артикулом і дата очікуваної поставки, якщо його немає.",
                  {"sku": SKU}, ["sku"]),
    "delivery_quote": (delivery_quote, "Вартість і строк доставки товарів у місто України. method: branch - відділення "
                       "перевізника, courier - курʼєр, pickup - самовивіз зі складу.",
                       {"city": {"type": "string", "minLength": 2, "maxLength": 60},
                        "method": {"type": "string", "enum": ["branch", "courier", "pickup"]},
                        "items": {"type": "array", "minItems": 1, "maxItems": 20, "items": {
                            "type": "object", "properties": {"sku": SKU, "quantity": {"type": "integer", "minimum": 1, "maximum": 100}},
                            "required": ["sku", "quantity"], "additionalProperties": False}}},
                       ["city", "method", "items"]),
    "create_return": (create_return, "Створити заявку на повернення товару з отриманого замовлення клієнта. "
                      "reason: not_suitable - не підійшов, якість нормальна; defect - зламався або не працює; "
                      "wrong_item - прийшов не той товар; damaged - пошкоджено при доставці. "
                      "Причину бери зі слів клієнта, не обирай вигіднішу. Якщо причина незрозуміла - спитай клієнта.",
                      {"order_id": ORDER_ID, "sku": SKU,
                       "reason": {"type": "string", "enum": ["not_suitable", "defect", "wrong_item", "damaged"]},
                       "quantity": {"type": "integer", "minimum": 1, "maximum": 100},
                       "comment": {"type": "string", "maxLength": 300}},
                      ["order_id", "sku", "reason"]),
    "list_my_returns": (list_my_returns, "Заявки на повернення за замовленням клієнта.", {"order_id": ORDER_ID}, ["order_id"]),
    "cancel_order": (cancel_order, "Скасувати замовлення клієнта, поки воно готується.", {"order_id": ORDER_ID}, ["order_id"]),
}
WORKFLOW_ONLY = {"list_my_returns", "cancel_order"}


def _schema(name: str) -> dict:
    _, _, props, required = TOOLS[name]
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def specs(names: set | None = None) -> list[dict]:
    allowed = names if names is not None else set(TOOLS) - WORKFLOW_ONLY
    return [{"type": "function", "function": {"name": name, "description": spec[1], "parameters": _schema(name)}}
            for name, spec in TOOLS.items() if name in allowed]


def normalize(arguments: dict) -> dict:
    out = dict(arguments)
    if isinstance(out.get("order_id"), (str, int)):
        out["order_id"] = re.sub(r"[\s№#]", "", str(out["order_id"]))
    if isinstance(out.get("sku"), str):
        out["sku"] = out["sku"].strip().upper()
    for item in out.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("sku"), str):
            item["sku"] = item["sku"].strip().upper()
    return out


def call(name: str, raw_arguments: str, ctx: Context, allowed: set | None = None) -> ToolResult:
    allowed = allowed if allowed is not None else set(TOOLS) - WORKFLOW_ONLY
    if name not in TOOLS or name not in allowed:
        return ToolResult("rejected", {"error": f"інструмента {name} немає"}, f"невідомий інструмент {name}")
    try:
        arguments = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError:
        return ToolResult("rejected", {"error": "аргументи не є JSON"}, "аргументи не є JSON")
    if not isinstance(arguments, dict):
        return ToolResult("rejected", {"error": "аргументи мають бути обʼєктом"}, "аргументи не обʼєкт")
    arguments = normalize(arguments)
    try:
        jsonschema.validate(arguments, _schema(name))
    except jsonschema.ValidationError as error:
        where = ".".join(str(p) for p in error.path) or "аргументи"
        message = f"{where}: {error.message}"
        return ToolResult("rejected", {"error": f"невірні аргументи - {message}"}, message, arguments)
    function = TOOLS[name][0]
    try:
        content = function(ctx, **arguments)
    except service.Unavailable as error:
        log.warning("shop unavailable: %s", error)
        return ToolResult("error", {"error": "unavailable", "message": "сервіс магазину тимчасово недоступний, дані отримати не вдалося"},
                          str(error), arguments)
    except service.ShopError as error:
        return ToolResult("error", {"error": error.code, "message": str(error)}, str(error), arguments)
    return ToolResult("ok", content, None, arguments)


def timed_call(name: str, raw_arguments: str, ctx: Context, allowed: set | None = None) -> tuple[ToolResult, float]:
    started = time.perf_counter()
    result = call(name, raw_arguments, ctx, allowed)
    return result, round(time.perf_counter() - started, 4)
