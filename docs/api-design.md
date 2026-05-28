# API Design

This project is API-first. The UI, local scripts, and future agents should call the same HTTP API.

## Main API Groups

- `/api/v1/accounts`: Xianyu account lifecycle, cookie import, QR login placeholder, login health check.
- `/api/v1/merchant`: merchant-ready workflows for store setup, auto-delivery product creation, inventory import, test paid orders, summary, and pending-work queues.
- `/api/v1/chats`: chat sessions, message history, send text/image, watcher toggles, manual takeover.
- `/api/v1/products`: templates, publish, down, restore, republish, batch price and stock.
- `/api/v1/products/remote`: sync adapter-returned remote products into local `products`.
- `/api/v1/skus`: SKU creation and card-kind binding.
- `/api/v1/cards`: card kinds, batches, import, inventory, delivery records, disable/return.
- `/api/v1/delivery`: delivery rules, templates, preview, tasks, retry, manual completion, logs.
- `/api/v1/delivery/links/{token}`: one-time delivery link read with expiry and view-limit enforcement.
- `/api/v1/orders`: order sync/import, inspect, risk mark, ignore.
- `/api/v1/refunds`: refund records and order interception.
- `/api/v1/replies`: keyword/regex/AI-placeholder reply rules and default reply.
- `/api/v1/open`: webhooks, API keys, auth verification, external card take, stock sync, open logs.
- `/api/v1/warehouse`: supplier/source records and purchase/inventory records.
- `/api/v1/stats`: dashboard counters and low-stock warnings.
- `/api/v1/system`: settings, SQLite backups, restore, scheduler job definitions.
- `/api/v1/system/jobs/{id}/run`, `/api/v1/system/jobs/run-due`: manual scheduler execution.
- `/`: lightweight built-in dashboard.

## Response Shape

```json
{
  "success": true,
  "data": {},
  "error": null
}
```

Errors use:

```json
{
  "success": false,
  "data": null,
  "error": {
    "code": "CARD_STOCK_EMPTY",
    "message": "card stock is not enough"
  }
}
```

## Adapter Boundary

The default adapter is `LocalXianyuAdapter`, which makes the business system testable without a live Xianyu session. Production integration uses `HttpXianyuAdapter` or `PlaywrightXianyuAdapter` as an HTTP sidecar boundary; services must not call browser or mtop details directly.

## Webhook Signing

Webhook dispatch sends canonical JSON with headers `X-Xianyu-Event`, `X-Xianyu-Timestamp`, and, when a secret is configured, `X-Xianyu-Signature: sha256=<hmac>`. The signature payload is `<timestamp>.<body>`.

## Open API Signing

Create keys through `/api/v1/open/api-keys`. Once an enabled key exists, protected open endpoints require `X-Xianyu-Key`, `X-Xianyu-Timestamp`, and `X-Xianyu-Signature`. The signature payload is `<timestamp>.<raw_body>`, with a five-minute timestamp tolerance, optional IP whitelist, and optional scope checks.

## Delivery Modes

Rules support `local_card`, `fixed_text`, `fixed_link`, `mixed`, `one_time_link`, and `external_api`. One-time links store encrypted delivery content in `delivery_links`; external API rules POST a rendered payload to `external_api_url` and expose the response through `{external_result}`.
