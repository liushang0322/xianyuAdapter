try:
    import pytest
except ModuleNotFoundError:  # pragma: no cover - import safety for stdlib unittest discovery.
    pytest = None

from tests.conftest import TestClient, unwrap


if pytest is not None:
    pytestmark = pytest.mark.skipif(TestClient is None, reason="FastAPI test dependencies are not installed")


def bootstrap_delivery(client):
    account = unwrap(client.post("/api/v1/accounts", json={"name": "main"}))
    unwrap(client.post("/api/v1/accounts/%s/login/cookie" % account["id"], json={"cookie": "cookie-value"}))
    checked = unwrap(client.post("/api/v1/accounts/%s/check" % account["id"]))
    assert checked["status"] == "active"

    template = unwrap(client.post("/api/v1/products/templates", json={
        "account_id": account["id"],
        "name": "vip template",
        "title": "VIP card",
        "description": "auto delivery",
        "price": 9.9,
    }))
    product = unwrap(client.post("/api/v1/products/publish", json={"account_id": account["id"], "template_id": template["id"]}))
    sku = unwrap(client.post("/api/v1/skus", json={"product_id": product["id"], "name": "monthly", "price": 9.9, "stock": 2, "remote_sku_id": "sku-month"}))

    kind = unwrap(client.post("/api/v1/cards/kinds", json={"name": "monthly cards", "low_stock_threshold": 1}))
    batch = unwrap(client.post("/api/v1/cards/batches", json={"kind_id": kind["id"], "name": "batch 1"}))
    imported = unwrap(client.post("/api/v1/cards/import", json={"kind_id": kind["id"], "batch_id": batch["id"], "cards": ["A-111", "B-222", "A-111"]}))
    assert imported["imported"] == 2
    assert imported["skipped"] == 1

    sku = unwrap(client.post("/api/v1/skus/%s/bind-card-kind" % sku["id"], json={"card_kind_id": kind["id"]}))
    delivery_template = unwrap(client.post("/api/v1/delivery/templates", json={"name": "default", "content": "Hi {buyer_name}, card={card_1}, order={order_id}"}))
    rule = unwrap(client.post("/api/v1/delivery/rules", json={
        "name": "auto monthly",
        "account_id": account["id"],
        "product_id": product["id"],
        "sku_id": sku["id"],
        "delivery_type": "local_card",
        "card_kind_id": kind["id"],
        "card_count": 1,
        "template_id": delivery_template["id"],
    }))
    return account, product, sku, kind, rule


def test_full_auto_delivery_flow_and_idempotency(client):
    account, product, sku, kind, rule = bootstrap_delivery(client)

    synced = unwrap(client.post("/api/v1/orders/sync", json={
        "account_id": account["id"],
        "orders": [{
            "remote_order_id": "O-1001",
            "remote_item_id": product["remote_item_id"],
            "remote_sku_id": "sku-month",
            "product_id": product["id"],
            "sku_id": sku["id"],
            "buyer_id": "buyer-1",
            "buyer_name": "Alice",
            "title": product["title"],
            "amount": 9.9,
            "status": "paid",
            "paid_at": "2026-01-01T00:00:00Z",
        }],
    }))
    assert synced[0]["delivery_task"]["status"] == "delivered"

    stock = unwrap(client.get("/api/v1/cards/stock", params={"kind_id": kind["id"]}))
    assert stock["delivered"] == 1
    assert stock["unused"] == 1

    sessions = unwrap(client.get("/api/v1/chats/sessions", params={"account_id": account["id"]}))
    assert len(sessions) == 1
    messages = unwrap(client.get("/api/v1/chats/%s/messages" % sessions[0]["id"]))
    assert "A-111" in messages[0]["content"]

    synced_again = unwrap(client.post("/api/v1/orders/sync", json={
        "account_id": account["id"],
        "orders": [{
            "remote_order_id": "O-1001",
            "product_id": product["id"],
            "sku_id": sku["id"],
            "buyer_id": "buyer-1",
            "buyer_name": "Alice",
            "title": product["title"],
            "amount": 9.9,
            "status": "paid",
        }],
    }))
    assert synced_again[0]["delivery_task"]["status"] == "delivered"
    stock_after = unwrap(client.get("/api/v1/cards/stock", params={"kind_id": kind["id"]}))
    assert stock_after["delivered"] == 1
    assert stock_after["unused"] == 1


def test_stock_empty_routes_to_manual_required(client):
    account, product, sku, kind, rule = bootstrap_delivery(client)
    for idx in range(3):
        unwrap(client.post("/api/v1/orders/sync", json={
            "account_id": account["id"],
            "orders": [{
                "remote_order_id": "O-empty-%s" % idx,
                "product_id": product["id"],
                "sku_id": sku["id"],
                "buyer_id": "buyer-%s" % idx,
                "buyer_name": "Buyer %s" % idx,
                "title": product["title"],
                "amount": 9.9,
                "status": "paid",
            }],
        }))
    tasks = unwrap(client.get("/api/v1/delivery/tasks"))
    assert any(task["status"] == "manual_required" for task in tasks)


def test_reply_rules_and_default(client):
    unwrap(client.post("/api/v1/replies/default", json={"content": "default answer"}))
    rule = unwrap(client.post("/api/v1/replies/rules", json={
        "name": "price reply",
        "match_type": "keyword",
        "keywords": ["price", "how much"],
        "reply_content": "fixed price",
        "priority": 1,
    }))
    matched = unwrap(client.post("/api/v1/replies/test", json={"text": "what price?"}))
    assert matched["matched"] is True
    assert matched["reply"] == "fixed price"
    fallback = unwrap(client.post("/api/v1/replies/test", json={"text": "unknown"}))
    assert fallback["reply"] == "default answer"


def test_open_card_take_and_product_batch_ops(client):
    account, product, sku, kind, rule = bootstrap_delivery(client)
    taken = unwrap(client.post("/api/v1/open/cards/take", json={"kind_id": kind["id"], "count": 1, "ref": "external-1"}))
    assert taken["cards"] == ["A-111"]
    assert unwrap(client.post("/api/v1/products/batch-price", json={"ids": [product["id"]], "price": 19.9}))["updated"] == 1
    assert unwrap(client.post("/api/v1/products/batch-stock", json={"sku_ids": [sku["id"]], "stock": 10}))["stock"] == 10
    assert unwrap(client.post("/api/v1/products/%s/down" % product["id"]))["status"] == "down"
    assert unwrap(client.post("/api/v1/products/%s/restore" % product["id"]))["status"] == "on_sale"


def test_dashboard_page_and_scheduler_endpoint(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "闲鱼自动发货 Dashboard" in page.text
    job = unwrap(client.post("/api/v1/system/jobs", json={"name": "products", "job_type": "product_sync", "interval_seconds": 60}))
    run = unwrap(client.post("/api/v1/system/jobs/%s/run" % job["id"]))
    assert run["result"]["ok"] is True
