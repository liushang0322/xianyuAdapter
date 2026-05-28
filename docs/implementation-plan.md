# Implementation Plan

Implemented in this version:

- FastAPI app factory and health endpoint.
- SQLite schema initialization.
- Account, chat, product, SKU, card, delivery, order, refund, reply, open, and audit APIs.
- Local Xianyu adapter for deterministic tests.
- Card import dedupe, encrypted storage, transactional allocation, delivery idempotency.
- Order sync to delivery task pipeline.
- Tests for account/product/card/delivery/idempotency/reply/open flows.
- HTTP/Playwright sidecar adapter mode selected through environment variables.
- Background scheduler for order sync, product sync, message polling, due-job execution, and manual job runs.
- Remote product sync upserts adapter-returned products into local `products`.
- Real webhook dispatch path with canonical JSON, HMAC-SHA256 signing, timeout handling, and open log status.
- Frontend dashboard at `/` showing stats and low-stock warnings.
- Message auto-reply executor for received and polled messages.
- One-time delivery links with encrypted content, expiry, and view limits.
- External API delivery mode with configurable payload and rendered result.
- Open API key creation, HMAC verification, optional IP whitelist, and scope checks.
- Warehouse sources and purchase/inventory records.

Next production hardening steps:

- Implement and deploy the external Playwright/HTTP sidecar against live Xianyu endpoints.
- Add authenticated users/roles for the dashboard and open APIs.
- Add durable webhook retry queues and dead-letter handling.
- Add operator-facing UI screens for warehouse and API key management.
