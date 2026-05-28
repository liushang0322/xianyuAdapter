# Xianyu Auto

Local, API-first Xianyu automation backend for card-key delivery, listing management, card inventory, order handling, auto replies, and integration hooks.

## What Is Implemented

- Account management with encrypted cookie storage and login health check boundary.
- Chat sessions, message history, text/image sending, message watcher toggles, manual takeover.
- Product templates, publishing through adapter boundary, down/restore/republish, batch price and stock.
- Remote product sync that upserts sidecar-returned Xianyu products into local inventory.
- SKU creation and SKU-to-card-kind binding.
- Card kinds, batches, deduplicated import, masked display, stock stats, transactional allocation, delivery records.
- Merchant workflows for one-call store setup, auto-delivery product setup, inventory import, test paid orders, and pending-work queues.
- Delivery templates, rule matching, task status machine, idempotent order delivery, retry, manual completion.
- Order sync/import, paid-order auto delivery, risk/ignore controls.
- Refund records that route non-delivered orders to manual handling.
- Keyword/regex/default reply rules and AI config placeholder.
- Automatic reply execution on received/polled messages unless manual takeover is enabled.
- Open APIs for webhook config, API keys, HMAC request verification, external card take, stock sync, logs.
- Stats, low-stock warnings, system settings, backups, and scheduler job definitions.
- HTTP/Playwright sidecar adapter mode for production integration without changing services.
- Background scheduler for continuous order/product/message jobs, plus manual run endpoints.
- Webhook dispatch with HMAC-SHA256 signatures and delivery logs.
- Local card, fixed text, one-time-link, and external-API delivery modes.
- Warehouse supplier/source and purchase/inventory record tracking.
- Built-in lightweight dashboard at `/`.
- Audit logs and docs.

## Install

```bash
python -m pip install -r requirements.txt
```

If local pip proxy/TLS settings block dependency installation, the service layer can still be validated with the stdlib tests below.

## Run

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8090
```

Open:

- `http://127.0.0.1:8090/`
- `http://127.0.0.1:8090/health`
- `http://127.0.0.1:8090/docs`

## Merchant Workflow

Use `/docs` to call these high-level merchant APIs first. They combine the lower-level account, product, card, delivery, order, and reply APIs into practical business actions.

1. Set up your store account:

```json
POST /api/v1/merchant/account/setup
{
  "name": "main-store",
  "cookie": "your-xianyu-cookie"
}
```

2. Create an auto-delivery product in one call:

```json
POST /api/v1/merchant/products/auto-delivery
{
  "account_id": 1,
  "title": "Video VIP Monthly Card",
  "price": 19.9,
  "sku_name": "Monthly",
  "cards": ["CARD-A", "CARD-B"],
  "delivery_message": "Order {order_id} card: {card_1}"
}
```

This creates the product template, publishes the product through the adapter, creates SKU, card kind, card batch, imports cards, creates the delivery template, and binds the delivery rule.

3. Test the delivery workflow without a real buyer:

```json
POST /api/v1/merchant/orders/test-paid
{
  "account_id": 1,
  "product_id": 1,
  "sku_id": 1,
  "remote_order_id": "TEST-001"
}
```

4. Import more inventory later:

```json
POST /api/v1/merchant/inventory/import
{
  "kind_id": 1,
  "source_name": "Supplier A",
  "cards": ["CARD-C", "CARD-D"],
  "amount": 20
}
```

5. Check daily work queues:

- `GET /api/v1/merchant/summary`
- `GET /api/v1/merchant/pending`

## Production Options

Environment variables:

- `XIANYU_AUTO_ADAPTER=local|http|playwright` selects the adapter.
- `XIANYU_API_BASE_URL` and `XIANYU_API_TOKEN` configure the HTTP/Playwright sidecar adapter.
- `XIANYU_SCHEDULER_ENABLED=true` starts the background scheduler on app startup.
- `XIANYU_SCHEDULER_TICK_SECONDS=30` controls scheduler polling frequency.
- `XIANYU_WEBHOOK_DISPATCH_ENABLED=true` sends matching webhooks immediately.
- `XIANYU_WEBHOOK_TIMEOUT_SECONDS=5` controls webhook HTTP timeout.
- `XIANYU_PUBLIC_BASE_URL=https://your-host` makes one-time delivery links absolute.

Webhook POST bodies use canonical JSON:

```json
{"event":"delivery.success","payload":{}}
```

When a webhook has a secret, requests include `X-Xianyu-Signature: sha256=<hmac>` where the HMAC is SHA-256 over `<timestamp>.<body>`.

Open API endpoints can be protected by creating an enabled key under `/api/v1/open/api-keys`. When at least one key exists, `/api/v1/open/cards/take` and `/api/v1/open/stock/sync` require `X-Xianyu-Key`, `X-Xianyu-Timestamp`, and `X-Xianyu-Signature` headers. The signature is SHA-256 HMAC over `<timestamp>.<raw_body>`.

## Test

```bash
python -m unittest discover -s tests -p "test_services_unittest.py"
```

When dependencies are installed:

```bash
pytest
```

## Adapter Boundary

The default `LocalXianyuAdapter` is deterministic and safe for local development. For production, set `XIANYU_AUTO_ADAPTER=http` or `playwright` and point `XIANYU_API_BASE_URL` at a sidecar exposing `/check-login`, `/messages/text`, `/messages/image`, `/products`, `/products/{id}/down`, `/products/{id}/restore`, `/orders/sync`, and `/products/sync`. Business services never call browser or mtop details directly.
