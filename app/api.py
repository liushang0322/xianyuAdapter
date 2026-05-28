from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, Request

from app.core.errors import AppError
from app.services import (
    AccountService,
    CardService,
    ChatService,
    DeliveryService,
    MerchantService,
    OpenService,
    OrderService,
    ProductService,
    RefundService,
    ReplyService,
    StatsService,
    SystemService,
    WarehouseService,
)


router = APIRouter(prefix="/api/v1")


def ok(data):
    return {"success": True, "data": data, "error": None}


def services(request: Request):
    db = request.app.state.db
    settings = request.app.state.settings
    adapter = request.app.state.adapter
    return {
        "accounts": AccountService(db, settings, adapter),
        "chats": ChatService(db, settings, adapter),
        "products": ProductService(db, settings, adapter),
        "cards": CardService(db, settings, adapter),
        "delivery": DeliveryService(db, settings, adapter),
        "merchant": MerchantService(db, settings, adapter),
        "orders": OrderService(db, settings, adapter),
        "replies": ReplyService(db, settings, adapter),
        "open": OpenService(db, settings, adapter),
        "refunds": RefundService(db, settings, adapter),
        "warehouse": WarehouseService(db, settings, adapter),
        "stats": StatsService(db, settings, adapter),
        "system": SystemService(db, settings, adapter),
    }


async def require_open_auth(
    request: Request,
    x_xianyu_key: Optional[str] = Header(default=None),
    x_xianyu_timestamp: Optional[str] = Header(default=None),
    x_xianyu_signature: Optional[str] = Header(default=None),
):
    open_service = OpenService(request.app.state.db, request.app.state.settings, request.app.state.adapter)
    if not open_service.requires_auth():
        return {"auth": "disabled"}
    body = (await request.body()).decode("utf-8")
    return open_service.verify_api_request(x_xianyu_key, x_xianyu_timestamp, body, x_xianyu_signature, ip=request.client.host if request.client else None, scope="open")


@router.post("/accounts")
def create_account(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["accounts"].create(payload))


@router.get("/merchant/summary")
def merchant_summary(svc=Depends(services)):
    return ok(svc["merchant"].operations_summary())


@router.get("/merchant/pending")
def merchant_pending(svc=Depends(services)):
    return ok(svc["merchant"].pending_work())


@router.post("/merchant/account/setup")
def merchant_account_setup(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["merchant"].ensure_account(payload))


@router.post("/merchant/defaults/setup")
def merchant_defaults_setup(payload: Dict[str, Any] = Body(default={}), svc=Depends(services)):
    return ok(svc["merchant"].setup_defaults(payload))


@router.post("/merchant/products/auto-delivery")
async def merchant_create_auto_delivery_product(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(await svc["merchant"].create_auto_delivery_product(payload))


@router.post("/merchant/inventory/import")
def merchant_import_inventory(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["merchant"].import_inventory(payload))


@router.post("/merchant/orders/test-paid")
def merchant_test_paid_order(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["merchant"].test_paid_order(payload))


@router.get("/accounts")
def list_accounts(status: Optional[str] = None, svc=Depends(services)):
    return ok(svc["accounts"].list(status=status))


@router.get("/accounts/{account_id}")
def get_account(account_id: int, reveal: bool = False, svc=Depends(services)):
    return ok(svc["accounts"].get(account_id, reveal=reveal))


@router.post("/accounts/{account_id}/login/cookie")
def import_cookie(account_id: int, payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["accounts"].import_cookie(account_id, payload["cookie"]))


@router.post("/accounts/{account_id}/login/qr")
def start_qr_login(account_id: int, svc=Depends(services)):
    account = svc["accounts"].get(account_id)
    return ok({"account": account, "status": "qr_login_ready", "message": "Use the browser profile to scan and then call /check"})


@router.post("/accounts/{account_id}/check")
async def check_account(account_id: int, svc=Depends(services)):
    return ok(await svc["accounts"].check(account_id))


@router.post("/accounts/{account_id}/enable")
def enable_account(account_id: int, svc=Depends(services)):
    return ok(svc["accounts"].set_status(account_id, "active"))


@router.post("/accounts/{account_id}/disable")
def disable_account(account_id: int, svc=Depends(services)):
    return ok(svc["accounts"].set_status(account_id, "disabled"))


@router.post("/chats/sessions")
def create_chat_session(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["chats"].create_session(payload))


@router.get("/chats/sessions")
def list_chat_sessions(account_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["chats"].list_sessions(account_id=account_id))


@router.get("/chats/{session_id}/messages")
def chat_messages(session_id: int, svc=Depends(services)):
    return ok(svc["chats"].messages(session_id))


@router.post("/chats/{session_id}/send-text")
async def send_text(session_id: int, payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(await svc["chats"].send_text(session_id, payload["text"]))


@router.post("/chats/{session_id}/send-image")
async def send_image(session_id: int, payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(await svc["chats"].send_image(session_id, payload["image_path"]))


@router.post("/chats/receive")
async def receive_message(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(await svc["chats"].receive_text(payload))


@router.post("/chats/watch/start")
def start_watch(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["chats"].watch_status(payload["account_id"], True))


@router.post("/chats/watch/stop")
def stop_watch(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["chats"].watch_status(payload["account_id"], False))


@router.post("/chats/{session_id}/manual-takeover")
def manual_takeover(session_id: int, payload: Dict[str, Any] = Body(default={}), svc=Depends(services)):
    return ok(svc["chats"].manual_takeover(session_id, payload.get("enabled", True)))


@router.post("/products/templates")
def create_product_template(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["products"].create_template(payload))


@router.get("/products/templates")
def list_product_templates(account_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["products"].list_templates(account_id=account_id))


@router.post("/products/publish")
async def publish_product(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(await svc["products"].publish(payload))


@router.get("/products")
def list_products(account_id: Optional[int] = None, status: Optional[str] = None, svc=Depends(services)):
    return ok(svc["products"].list_products(account_id=account_id, status=status))


@router.get("/products/remote")
async def sync_remote_products(account_id: int, svc=Depends(services)):
    return ok(await svc["products"].sync_remote(account_id))


@router.post("/products/{product_id}/down")
async def down_product(product_id: int, svc=Depends(services)):
    return ok(await svc["products"].set_status(product_id, "down"))


@router.post("/products/{product_id}/restore")
async def restore_product(product_id: int, svc=Depends(services)):
    return ok(await svc["products"].set_status(product_id, "on_sale"))


@router.post("/products/{product_id}/republish")
async def republish_product(product_id: int, svc=Depends(services)):
    return ok(await svc["products"].republish(product_id))


@router.post("/products/batch-price")
def batch_price(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["products"].batch_price(payload.get("ids", []), payload["price"]))


@router.post("/products/batch-stock")
def batch_stock(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["products"].batch_stock(payload.get("sku_ids", []), payload["stock"]))


@router.post("/skus")
def create_sku(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["products"].create_sku(payload))


@router.get("/skus")
def list_skus(product_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["products"].list_skus(product_id=product_id))


@router.post("/skus/{sku_id}/bind-card-kind")
def bind_card_kind(sku_id: int, payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["products"].bind_card_kind(sku_id, payload["card_kind_id"]))


@router.post("/skus/{sku_id}/unbind-card-kind")
def unbind_card_kind(sku_id: int, svc=Depends(services)):
    return ok(svc["products"].bind_card_kind(sku_id, None))


@router.post("/cards/kinds")
def create_card_kind(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["cards"].create_kind(payload))


@router.get("/cards/kinds")
def list_card_kinds(svc=Depends(services)):
    return ok(svc["cards"].list_kinds())


@router.post("/cards/batches")
def create_card_batch(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["cards"].create_batch(payload))


@router.post("/cards/import")
def import_cards(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["cards"].import_cards(payload))


@router.get("/cards")
def list_cards(kind_id: Optional[int] = None, status: Optional[str] = None, reveal: bool = False, svc=Depends(services)):
    return ok(svc["cards"].list_cards(kind_id=kind_id, status=status, reveal=reveal))


@router.post("/cards/{card_id}/disable")
def disable_card(card_id: int, svc=Depends(services)):
    return ok(svc["cards"].disable(card_id))


@router.post("/cards/{card_id}/return")
def return_card(card_id: int, svc=Depends(services)):
    return ok(svc["cards"].return_card(card_id))


@router.get("/cards/stock")
def card_stock(kind_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["cards"].stock(kind_id=kind_id))


@router.get("/cards/delivery-records")
def delivery_records(svc=Depends(services)):
    return ok(svc["cards"].delivery_records())


@router.post("/delivery/templates")
def create_delivery_template(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["delivery"].create_template(payload))


@router.get("/delivery/templates")
def list_delivery_templates(svc=Depends(services)):
    return ok(svc["delivery"].list_templates())


@router.post("/delivery/templates/preview")
def preview_delivery_template(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["delivery"].preview(payload))


@router.post("/delivery/rules")
def create_delivery_rule(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["delivery"].create_rule(payload))


@router.get("/delivery/rules")
def list_delivery_rules(svc=Depends(services)):
    return ok(svc["delivery"].list_rules())


@router.get("/delivery/tasks")
def list_delivery_tasks(status: Optional[str] = None, svc=Depends(services)):
    return ok(svc["delivery"].list_tasks(status=status))


@router.post("/delivery/tasks/{task_id}/process")
def process_delivery_task(task_id: int, svc=Depends(services)):
    return ok(svc["delivery"].process_task(task_id))


@router.post("/delivery/tasks/{task_id}/retry")
def retry_delivery_task(task_id: int, svc=Depends(services)):
    return ok(svc["delivery"].retry(task_id))


@router.post("/delivery/tasks/{task_id}/manual-complete")
def manual_complete_delivery_task(task_id: int, payload: Dict[str, Any] = Body(default={}), svc=Depends(services)):
    return ok(svc["delivery"].manual_complete(task_id, payload.get("note", "manual complete")))


@router.get("/delivery/logs")
def delivery_logs(task_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["delivery"].logs(task_id=task_id))


@router.get("/delivery/links/{token}")
def read_delivery_link(token: str, svc=Depends(services)):
    return ok(svc["delivery"].read_link(token))


@router.post("/orders/sync")
def sync_orders(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    orders = payload.get("orders", [])
    result = []
    for item in orders:
        item.setdefault("account_id", payload.get("account_id"))
        order = svc["orders"].upsert_order(item)
        task = None
        if order["status"] in ("paid", "wait_deliver"):
            task = svc["delivery"].ensure_task_for_order(order["id"])
            if task and task["status"] in ("pending", "retrying"):
                task = svc["delivery"].process_task(task["id"])
        result.append({"order": order, "delivery_task": task})
    return ok(result)


@router.get("/orders")
def list_orders(account_id: Optional[int] = None, status: Optional[str] = None, svc=Depends(services)):
    return ok(svc["orders"].list(account_id=account_id, status=status))


@router.get("/orders/{order_id}")
def get_order(order_id: int, svc=Depends(services)):
    from app.services import require_row

    return ok(require_row(svc["orders"].db, "orders", order_id, "order not found"))


@router.post("/orders/{order_id}/inspect")
def inspect_order(order_id: int, svc=Depends(services)):
    return ok(svc["orders"].inspect(order_id))


@router.post("/orders/{order_id}/mark-risk")
def mark_order_risk(order_id: int, payload: Dict[str, Any] = Body(default={}), svc=Depends(services)):
    return ok(svc["orders"].mark_risk(order_id, payload.get("risk", True)))


@router.post("/orders/{order_id}/ignore")
def ignore_order(order_id: int, svc=Depends(services)):
    return ok(svc["orders"].ignore(order_id))


@router.post("/refunds")
def create_refund(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["refunds"].upsert(payload))


@router.get("/refunds")
def list_refunds(account_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["refunds"].list(account_id=account_id))


@router.post("/replies/rules")
def create_reply_rule(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["replies"].create_rule(payload))


@router.get("/replies/rules")
def list_reply_rules(svc=Depends(services)):
    return ok(svc["replies"].list_rules())


@router.post("/replies/test")
def test_reply(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["replies"].test(payload))


@router.post("/replies/default")
def save_default_reply(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["replies"].save_default(payload["content"]))


@router.post("/replies/ai-config")
def save_ai_config(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["replies"].save_ai_config(payload))


@router.post("/open/webhooks")
def create_webhook(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["open"].create_webhook(payload))


@router.get("/open/webhooks")
def list_webhooks(svc=Depends(services)):
    return ok(svc["open"].list_webhooks())


@router.post("/open/api-keys")
def create_api_key(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["open"].create_api_key(payload))


@router.get("/open/api-keys")
def list_api_keys(svc=Depends(services)):
    return ok(svc["open"].list_api_keys())


@router.post("/open/api-keys/{key_id}/disable")
def disable_api_key(key_id: str, svc=Depends(services)):
    return ok(svc["open"].set_api_key_enabled(key_id, False))


@router.post("/open/api-keys/{key_id}/enable")
def enable_api_key(key_id: str, svc=Depends(services)):
    return ok(svc["open"].set_api_key_enabled(key_id, True))


@router.post("/open/auth/verify")
def verify_open_auth(request: Request, payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    client_ip = payload.get("ip") or (request.client.host if request and request.client else None)
    return ok(svc["open"].verify_api_request(payload["key_id"], payload["timestamp"], payload.get("body", ""), payload["signature"], ip=client_ip, scope=payload.get("scope")))


@router.post("/open/cards/take")
def open_take_cards(payload: Dict[str, Any] = Body(...), svc=Depends(services), auth=Depends(require_open_auth)):
    return ok(svc["cards"].open_take(payload))


@router.post("/open/stock/sync")
def open_stock_sync(payload: Dict[str, Any] = Body(...), svc=Depends(services), auth=Depends(require_open_auth)):
    return ok(svc["open"].stock_sync(payload))


@router.post("/open/events/emit")
def emit_open_event(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["open"].emit_event(payload["event"], payload.get("payload", {})))


@router.get("/open/logs")
def open_logs(svc=Depends(services)):
    return ok(svc["open"].logs())


@router.post("/warehouse/sources")
def create_warehouse_source(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["warehouse"].create_source(payload))


@router.get("/warehouse/sources")
def list_warehouse_sources(svc=Depends(services)):
    return ok(svc["warehouse"].list_sources())


@router.post("/warehouse/records")
def create_warehouse_record(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["warehouse"].create_record(payload))


@router.get("/warehouse/records")
def list_warehouse_records(kind_id: Optional[int] = None, source_id: Optional[int] = None, svc=Depends(services)):
    return ok(svc["warehouse"].list_records(kind_id=kind_id, source_id=source_id))


@router.get("/audit/logs")
def audit_logs(request: Request):
    return ok(request.app.state.db.fetchall("SELECT * FROM audit_logs ORDER BY id DESC"))


@router.get("/stats/dashboard")
def stats_dashboard(svc=Depends(services)):
    return ok(svc["stats"].dashboard())


@router.get("/stats/low-stock")
def stats_low_stock(svc=Depends(services)):
    return ok(svc["stats"].low_stock())


@router.get("/system/settings")
def get_settings(svc=Depends(services)):
    return ok(svc["system"].get_settings())


@router.post("/system/settings")
def save_settings(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["system"].save_settings(payload))


@router.post("/system/backups")
def create_backup(payload: Dict[str, Any] = Body(default={}), svc=Depends(services)):
    return ok(svc["system"].create_backup(payload.get("target_path")))


@router.post("/system/backups/restore")
def restore_backup(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["system"].restore_backup(payload["source_path"]))


@router.post("/system/jobs")
def create_job(payload: Dict[str, Any] = Body(...), svc=Depends(services)):
    return ok(svc["system"].create_job(payload))


@router.get("/system/jobs")
def list_jobs(svc=Depends(services)):
    return ok(svc["system"].list_jobs())


@router.post("/system/jobs/run-due")
async def run_due_jobs(request: Request):
    return ok(await request.app.state.scheduler.run_due_jobs())


@router.post("/system/jobs/{job_id}/run")
async def run_job(job_id: int, request: Request):
    return ok(await request.app.state.scheduler.run_job(job_id))


@router.post("/system/jobs/{job_id}/enable")
def enable_job(job_id: int, svc=Depends(services)):
    return ok(svc["system"].set_job_enabled(job_id, True))


@router.post("/system/jobs/{job_id}/disable")
def disable_job(job_id: int, svc=Depends(services)):
    return ok(svc["system"].set_job_enabled(job_id, False))
