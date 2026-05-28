# Database Schema

The runtime uses SQLite and initializes schema automatically on app start.

Important tables:

- `xianyu_accounts`: account profile, encrypted cookie, status, settings.
- `chat_sessions`, `messages`: IM sessions and local message records.
- `product_templates`, `products`, `product_skus`: local product model and SKU-card binding.
- `card_kinds`, `card_batches`, `card_keys`: card inventory, encrypted card content, lock/delivery state.
- `delivery_templates`, `delivery_rules`, `delivery_tasks`, `delivery_logs`, `delivery_links`: delivery engine, task logs, and one-time encrypted delivery links.
- `orders`, `refunds`: order and refund state.
- `reply_rules`: keyword/regex/AI-placeholder replies.
- `webhooks`, `open_api_keys`, `open_logs`, `audit_logs`: integration, HMAC API auth, and observability.
- `warehouse_sources`, `warehouse_records`: supplier and purchase/inventory tracking.

Card content is stored as encrypted local text plus a SHA-256 hash for dedupe.
Delivery link content and API key secrets are encrypted with the same local secret-key mechanism.
