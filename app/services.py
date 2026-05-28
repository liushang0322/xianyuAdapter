import json
import os
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta

try:
    import httpx
except ModuleNotFoundError:  # pragma: no cover - optional dependency for local stdlib tests.
    httpx = None

from app.adapters.xianyu import LocalXianyuAdapter
from app.core.database import row_to_dict
from app.core.errors import AppError, NotFoundError
from app.core.security import content_hash, decrypt_text, encrypt_text, mask_secret, verify_signature
from app.webhooks import WebhookDispatcher


def now_iso():
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def sqlite_time(dt=None):
    return (dt or datetime.utcnow()).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def dumps(value):
    return json.dumps(value if value is not None else {}, ensure_ascii=False, separators=(",", ":"))


def loads(value, default=None):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def require_row(db, table, row_id, message=None):
    row = db.fetchone("SELECT * FROM %s WHERE id=?" % table, [row_id])
    if not row:
        raise NotFoundError(message or "%s %s not found" % (table, row_id))
    return row


class BaseService:
    def __init__(self, db, settings, adapter=None):
        self.db = db
        self.settings = settings
        self.adapter = adapter or LocalXianyuAdapter()

    def audit(self, action, resource_type=None, resource_id=None, before=None, after=None, actor="system"):
        self.db.execute(
            "INSERT INTO audit_logs(actor, action, resource_type, resource_id, before_json, after_json) VALUES(?,?,?,?,?,?)",
            [actor, action, resource_type, str(resource_id) if resource_id is not None else None, dumps(before or {}), dumps(after or {})],
        )


class AccountService(BaseService):
    def create(self, payload):
        name = payload.get("name") or payload.get("nickname") or "xianyu-account"
        profile_path = payload.get("profile_path") or "browser_profiles/account_%s" % int(datetime.utcnow().timestamp())
        account_id = self.db.execute(
            "INSERT INTO xianyu_accounts(name, nickname, xianyu_user_id, profile_path, status, settings_json) VALUES(?,?,?,?,?,?)",
            [name, payload.get("nickname"), payload.get("xianyu_user_id"), profile_path, payload.get("status", "disabled"), dumps(payload.get("settings", {}))],
        )
        row = self.get(account_id)
        self.audit("account.create", "account", account_id, after=row)
        return row

    def list(self, status=None):
        if status:
            rows = self.db.fetchall("SELECT * FROM xianyu_accounts WHERE status=? ORDER BY id DESC", [status])
        else:
            rows = self.db.fetchall("SELECT * FROM xianyu_accounts ORDER BY id DESC")
        for row in rows:
            row.pop("cookie_encrypted", None)
            row["settings"] = loads(row.pop("settings_json"), {})
        return rows

    def get(self, account_id, reveal=False):
        row = require_row(self.db, "xianyu_accounts", account_id, "account not found")
        cookie = row.pop("cookie_encrypted", None)
        if reveal and cookie:
            row["cookie"] = decrypt_text(cookie, self.settings.secret_key)
        elif cookie:
            row["cookie"] = mask_secret(decrypt_text(cookie, self.settings.secret_key))
        else:
            row["cookie"] = None
        row["settings"] = loads(row.pop("settings_json"), {})
        return row

    def raw(self, account_id):
        return require_row(self.db, "xianyu_accounts", account_id, "account not found")

    def import_cookie(self, account_id, cookie):
        require_row(self.db, "xianyu_accounts", account_id, "account not found")
        encrypted = encrypt_text(cookie, self.settings.secret_key)
        self.db.execute(
            "UPDATE xianyu_accounts SET cookie_encrypted=?, status='active', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            [encrypted, account_id],
        )
        self.audit("account.import_cookie", "account", account_id)
        return self.get(account_id)

    async def check(self, account_id):
        raw = self.raw(account_id)
        result = await self.adapter.check_login(raw)
        status = "active" if result.get("valid") else "expired"
        self.db.execute(
            "UPDATE xianyu_accounts SET status=?, nickname=COALESCE(?, nickname), xianyu_user_id=COALESCE(?, xianyu_user_id), last_check_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            [status, result.get("nickname"), result.get("xianyu_user_id"), account_id],
        )
        row = self.get(account_id)
        row["login_check"] = result
        return row

    def set_status(self, account_id, status):
        require_row(self.db, "xianyu_accounts", account_id, "account not found")
        self.db.execute("UPDATE xianyu_accounts SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [status, account_id])
        self.audit("account.%s" % status, "account", account_id)
        return self.get(account_id)


class ChatService(BaseService):
    def create_session(self, payload):
        account_id = payload["account_id"]
        require_row(self.db, "xianyu_accounts", account_id, "account not found")
        remote_session_id = payload.get("remote_session_id") or "local_session_%s_%s" % (account_id, payload.get("buyer_id", "buyer"))
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO chat_sessions(account_id, remote_session_id, buyer_id, buyer_name, product_id, title) VALUES(?,?,?,?,?,?)",
                [account_id, remote_session_id, payload.get("buyer_id"), payload.get("buyer_name"), payload.get("product_id"), payload.get("title")],
            )
            row = conn.execute("SELECT * FROM chat_sessions WHERE account_id=? AND remote_session_id=?", [account_id, remote_session_id]).fetchone()
        return dict(row)

    def list_sessions(self, account_id=None):
        if account_id:
            return self.db.fetchall("SELECT * FROM chat_sessions WHERE account_id=? ORDER BY COALESCE(last_message_at, created_at) DESC", [account_id])
        return self.db.fetchall("SELECT * FROM chat_sessions ORDER BY COALESCE(last_message_at, created_at) DESC")

    def messages(self, session_id):
        require_row(self.db, "chat_sessions", session_id, "session not found")
        return self.db.fetchall("SELECT * FROM messages WHERE session_id=? ORDER BY id ASC", [session_id])

    async def send_text(self, session_id, text):
        session = require_row(self.db, "chat_sessions", session_id, "session not found")
        account = require_row(self.db, "xianyu_accounts", session["account_id"], "account not found")
        result = await self.adapter.send_text(account, session, text)
        msg_id = self.db.execute(
            "INSERT INTO messages(session_id, account_id, remote_message_id, direction, content_type, content, raw_payload_json) VALUES(?,?,?,?,?,?,?)",
            [session_id, session["account_id"], result.get("remote_message_id"), "out", "text", text, dumps(result)],
        )
        self.db.execute("UPDATE chat_sessions SET last_message_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [session_id])
        return require_row(self.db, "messages", msg_id, "message not found")

    async def send_image(self, session_id, image_path):
        session = require_row(self.db, "chat_sessions", session_id, "session not found")
        account = require_row(self.db, "xianyu_accounts", session["account_id"], "account not found")
        result = await self.adapter.send_image(account, session, image_path)
        msg_id = self.db.execute(
            "INSERT INTO messages(session_id, account_id, remote_message_id, direction, content_type, content, raw_payload_json) VALUES(?,?,?,?,?,?,?)",
            [session_id, session["account_id"], result.get("remote_message_id"), "out", "image", image_path, dumps(result)],
        )
        return require_row(self.db, "messages", msg_id, "message not found")

    async def receive_text(self, payload):
        session = self.create_session(payload)
        msg_id = self.db.execute(
            "INSERT INTO messages(session_id, account_id, remote_message_id, direction, content_type, content, raw_payload_json) VALUES(?,?,?,?,?,?,?)",
            [session["id"], session["account_id"], payload.get("remote_message_id"), "in", "text", payload.get("content", ""), dumps(payload)],
        )
        self.db.execute("UPDATE chat_sessions SET last_message_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [session["id"]])
        message = require_row(self.db, "messages", msg_id, "message not found")
        if not session.get("manual_takeover") and payload.get("auto_reply", True):
            reply = await ReplyService(self.db, self.settings, self.adapter).auto_reply(message["id"])
            if reply:
                message["auto_reply"] = reply
        return message

    def manual_takeover(self, session_id, enabled=True):
        require_row(self.db, "chat_sessions", session_id, "session not found")
        self.db.execute("UPDATE chat_sessions SET manual_takeover=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [1 if enabled else 0, session_id])
        return require_row(self.db, "chat_sessions", session_id, "session not found")

    def watch_status(self, account_id, enabled):
        account = require_row(self.db, "xianyu_accounts", account_id, "account not found")
        settings = loads(account.get("settings_json"), {})
        settings["watch_messages"] = bool(enabled)
        self.db.execute("UPDATE xianyu_accounts SET settings_json=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [dumps(settings), account_id])
        return {"account_id": account_id, "watch_messages": bool(enabled)}


class ProductService(BaseService):
    def create_template(self, payload):
        template_id = self.db.execute(
            "INSERT INTO product_templates(account_id, name, title, description, price, category_id, images_json, attrs_json) VALUES(?,?,?,?,?,?,?,?)",
            [payload.get("account_id"), payload.get("name", payload.get("title", "template")), payload["title"], payload.get("description", ""), payload.get("price", 0), payload.get("category_id"), dumps(payload.get("images", [])), dumps(payload.get("attrs", {}))],
        )
        return require_row(self.db, "product_templates", template_id, "template not found")

    def list_templates(self, account_id=None):
        if account_id:
            return self.db.fetchall("SELECT * FROM product_templates WHERE account_id=? OR account_id IS NULL ORDER BY id DESC", [account_id])
        return self.db.fetchall("SELECT * FROM product_templates ORDER BY id DESC")

    async def publish(self, payload):
        account_id = payload["account_id"]
        account = require_row(self.db, "xianyu_accounts", account_id, "account not found")
        template = None
        if payload.get("template_id"):
            template = require_row(self.db, "product_templates", payload["template_id"], "template not found")
        title = payload.get("title") or (template and template["title"])
        if not title:
            raise AppError("PRODUCT_TITLE_REQUIRED", "product title is required")
        description = payload.get("description") if "description" in payload else (template and template["description"]) or ""
        price = payload.get("price") if "price" in payload else (template and template["price"]) or 0
        images = payload.get("images") if "images" in payload else loads(template.get("images_json"), []) if template else []
        adapter_result = await self.adapter.publish_product(account, payload)
        product_id = self.db.execute(
            "INSERT INTO products(account_id, template_id, remote_item_id, title, description, price, status, images_json, category_id, raw_payload_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [account_id, payload.get("template_id"), adapter_result.get("remote_item_id"), title, description, price, adapter_result.get("status", "on_sale"), dumps(images), payload.get("category_id") or (template and template.get("category_id")), dumps(payload)],
        )
        return require_row(self.db, "products", product_id, "product not found")

    def list_products(self, account_id=None, status=None):
        sql = "SELECT * FROM products WHERE 1=1"
        params = []
        if account_id:
            sql += " AND account_id=?"
            params.append(account_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC"
        return self.db.fetchall(sql, params)

    def upsert_remote_product(self, account_id, payload):
        require_row(self.db, "xianyu_accounts", account_id, "account not found")
        remote_item_id = payload.get("remote_item_id") or payload.get("item_id") or payload.get("id")
        if not remote_item_id:
            raise AppError("REMOTE_ITEM_ID_REQUIRED", "remote item id is required")
        existing = self.db.fetchone("SELECT * FROM products WHERE account_id=? AND remote_item_id=?", [account_id, str(remote_item_id)])
        title = payload.get("title") or payload.get("name") or (existing and existing.get("title")) or "remote product"
        description = payload.get("description") or (existing and existing.get("description")) or ""
        price = payload.get("price", existing.get("price") if existing else 0)
        status = payload.get("status") or (existing and existing.get("status")) or "remote"
        images = payload.get("images") or payload.get("image_urls") or loads(existing.get("images_json"), []) if existing else payload.get("images", []) or payload.get("image_urls", [])
        if existing:
            self.db.execute(
                "UPDATE products SET title=?, description=?, price=?, status=?, images_json=?, category_id=?, raw_payload_json=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                [title, description, price, status, dumps(images), payload.get("category_id", existing.get("category_id")), dumps(payload), existing["id"]],
            )
            return require_row(self.db, "products", existing["id"], "product not found")
        product_id = self.db.execute(
            "INSERT INTO products(account_id, remote_item_id, title, description, price, status, images_json, category_id, raw_payload_json) VALUES(?,?,?,?,?,?,?,?,?)",
            [account_id, str(remote_item_id), title, description, price, status, dumps(images), payload.get("category_id"), dumps(payload)],
        )
        return require_row(self.db, "products", product_id, "product not found")

    async def sync_remote(self, account_id):
        account = require_row(self.db, "xianyu_accounts", account_id, "account not found")
        remote_products = await self.adapter.sync_products(account)
        synced = []
        for item in remote_products:
            synced.append(self.upsert_remote_product(account_id, item))
        return {"account_id": account_id, "products": synced}

    async def set_status(self, product_id, status):
        product = require_row(self.db, "products", product_id, "product not found")
        account = require_row(self.db, "xianyu_accounts", product["account_id"], "account not found")
        if status == "down":
            await self.adapter.down_product(account, product.get("remote_item_id"))
        if status == "on_sale":
            await self.adapter.restore_product(account, product.get("remote_item_id"))
        self.db.execute("UPDATE products SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [status, product_id])
        return require_row(self.db, "products", product_id, "product not found")

    async def republish(self, product_id):
        product = await self.set_status(product_id, "on_sale")
        self.db.execute("INSERT INTO audit_logs(action, resource_type, resource_id, after_json) VALUES(?,?,?,?)", ["product.republish", "product", product_id, dumps(product)])
        return product

    def batch_price(self, ids, price):
        with self.db.transaction() as conn:
            for product_id in ids:
                conn.execute("UPDATE products SET price=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [price, product_id])
        return {"updated": len(ids), "price": price}

    def batch_stock(self, sku_ids, stock):
        with self.db.transaction() as conn:
            for sku_id in sku_ids:
                conn.execute("UPDATE product_skus SET stock=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [stock, sku_id])
        return {"updated": len(sku_ids), "stock": stock}

    def create_sku(self, payload):
        require_row(self.db, "products", payload["product_id"], "product not found")
        sku_id = self.db.execute(
            "INSERT INTO product_skus(product_id, name, price, stock, remote_sku_id, card_kind_id, delivery_rule_id, status) VALUES(?,?,?,?,?,?,?,?)",
            [payload["product_id"], payload["name"], payload.get("price", 0), payload.get("stock", 0), payload.get("remote_sku_id"), payload.get("card_kind_id"), payload.get("delivery_rule_id"), payload.get("status", "active")],
        )
        return require_row(self.db, "product_skus", sku_id, "sku not found")

    def list_skus(self, product_id=None):
        if product_id:
            return self.db.fetchall("SELECT * FROM product_skus WHERE product_id=? ORDER BY id DESC", [product_id])
        return self.db.fetchall("SELECT * FROM product_skus ORDER BY id DESC")

    def bind_card_kind(self, sku_id, card_kind_id):
        require_row(self.db, "product_skus", sku_id, "sku not found")
        if card_kind_id is not None:
            require_row(self.db, "card_kinds", card_kind_id, "card kind not found")
        self.db.execute("UPDATE product_skus SET card_kind_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [card_kind_id, sku_id])
        return require_row(self.db, "product_skus", sku_id, "sku not found")


class CardService(BaseService):
    def create_kind(self, payload):
        kind_id = self.db.execute(
            "INSERT INTO card_kinds(name, description, fields_schema_json, low_stock_threshold, status) VALUES(?,?,?,?,?)",
            [payload["name"], payload.get("description", ""), dumps(payload.get("fields_schema", {})), payload.get("low_stock_threshold", 5), payload.get("status", "active")],
        )
        return require_row(self.db, "card_kinds", kind_id, "card kind not found")

    def list_kinds(self):
        rows = self.db.fetchall("SELECT * FROM card_kinds ORDER BY id DESC")
        for row in rows:
            stock = self.stock(kind_id=row["id"])
            row["stock"] = stock
        return rows

    def create_batch(self, payload):
        require_row(self.db, "card_kinds", payload["kind_id"], "card kind not found")
        batch_id = self.db.execute(
            "INSERT INTO card_batches(kind_id, name, source, status) VALUES(?,?,?,?)",
            [payload["kind_id"], payload.get("name", "batch"), payload.get("source"), payload.get("status", "active")],
        )
        return require_row(self.db, "card_batches", batch_id, "card batch not found")

    def import_cards(self, payload):
        kind_id = payload["kind_id"]
        require_row(self.db, "card_kinds", kind_id, "card kind not found")
        batch_id = payload.get("batch_id")
        if not batch_id:
            batch_id = self.create_batch({"kind_id": kind_id, "name": payload.get("batch_name", "import")})["id"]
        cards = payload.get("cards") or []
        imported = 0
        skipped = 0
        with self.db.transaction() as conn:
            for idx, card in enumerate(cards):
                value = card.strip() if isinstance(card, str) else dumps(card)
                if not value:
                    skipped += 1
                    continue
                enc = encrypt_text(value, self.settings.secret_key)
                h = content_hash(value)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO card_keys(kind_id, batch_id, content_encrypted, content_hash, priority, sort_order, status) VALUES(?,?,?,?,?,?, 'unused')",
                    [kind_id, batch_id, enc, h, payload.get("priority", 100), idx],
                )
                if cur.rowcount:
                    imported += 1
                else:
                    skipped += 1
        return {"kind_id": kind_id, "batch_id": batch_id, "imported": imported, "skipped": skipped}

    def list_cards(self, kind_id=None, status=None, reveal=False):
        sql = "SELECT * FROM card_keys WHERE 1=1"
        params = []
        if kind_id:
            sql += " AND kind_id=?"
            params.append(kind_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC"
        rows = self.db.fetchall(sql, params)
        for row in rows:
            plain = decrypt_text(row.pop("content_encrypted"), self.settings.secret_key)
            row["content"] = plain if reveal else mask_secret(plain)
        return rows

    def stock(self, kind_id=None):
        sql = "SELECT kind_id, status, COUNT(*) as count FROM card_keys"
        params = []
        if kind_id:
            sql += " WHERE kind_id=?"
            params.append(kind_id)
        sql += " GROUP BY kind_id, status"
        rows = self.db.fetchall(sql, params)
        result = {}
        for row in rows:
            result.setdefault(str(row["kind_id"]), {})[row["status"]] = row["count"]
        return result.get(str(kind_id), {}) if kind_id else result

    def disable(self, card_id):
        require_row(self.db, "card_keys", card_id, "card not found")
        self.db.execute("UPDATE card_keys SET status='invalid', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('unused','locked')", [card_id])
        return self.list_cards(status=None, reveal=False)

    def return_card(self, card_id):
        require_row(self.db, "card_keys", card_id, "card not found")
        self.db.execute("UPDATE card_keys SET status='returned', updated_at=CURRENT_TIMESTAMP WHERE id=?", [card_id])
        return require_row(self.db, "card_keys", card_id, "card not found")

    def allocate_cards(self, conn, kind_id, count, task_id):
        rows = conn.execute(
            "SELECT * FROM card_keys WHERE kind_id=? AND status='unused' ORDER BY priority ASC, sort_order ASC, id ASC LIMIT ?",
            [kind_id, count],
        ).fetchall()
        if len(rows) < count:
            raise AppError("CARD_STOCK_EMPTY", "card stock is not enough")
        ids = [row["id"] for row in rows]
        for card_id in ids:
            conn.execute("UPDATE card_keys SET status='locked', locked_by_task_id=?, locked_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='unused'", [task_id, card_id])
        return [dict(row) for row in rows]

    def mark_delivered(self, conn, cards, order_id=None, delivered_ref=None):
        for row in cards:
            conn.execute(
                "UPDATE card_keys SET status='delivered', delivered_order_id=?, delivered_ref=?, delivered_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                [order_id, delivered_ref, row["id"]],
            )

    def delivery_records(self):
        rows = self.db.fetchall("SELECT * FROM card_keys WHERE status IN ('delivered','returned') ORDER BY delivered_at DESC, id DESC")
        for row in rows:
            plain = decrypt_text(row.pop("content_encrypted"), self.settings.secret_key)
            row["content"] = mask_secret(plain)
        return rows

    def open_take(self, payload):
        kind_id = payload["kind_id"]
        count = payload.get("count", 1)
        ref = payload.get("ref") or "open_%s" % now_iso()
        with self.db.transaction() as conn:
            cards = self.allocate_cards(conn, kind_id, count, None)
            self.mark_delivered(conn, cards, delivered_ref=ref)
        plain_cards = [decrypt_text(card["content_encrypted"], self.settings.secret_key) for card in cards]
        self.db.execute("INSERT INTO open_logs(action, request_json, response_json) VALUES(?,?,?)", ["cards.take", dumps(payload), dumps({"cards": plain_cards})])
        return {"ref": ref, "cards": plain_cards}


class DeliveryService(BaseService):
    def __init__(self, db, settings, adapter=None):
        super().__init__(db, settings, adapter)
        self.card_service = CardService(db, settings, adapter)

    def create_template(self, payload):
        template_id = self.db.execute(
            "INSERT INTO delivery_templates(name, content, enabled) VALUES(?,?,?)",
            [payload["name"], payload["content"], 1 if payload.get("enabled", True) else 0],
        )
        return require_row(self.db, "delivery_templates", template_id, "template not found")

    def list_templates(self):
        return self.db.fetchall("SELECT * FROM delivery_templates ORDER BY id DESC")

    def create_rule(self, payload):
        if payload.get("card_kind_id"):
            require_row(self.db, "card_kinds", payload["card_kind_id"], "card kind not found")
        rule_id = self.db.execute(
            "INSERT INTO delivery_rules(name, account_id, product_id, sku_id, trigger_event, delay_seconds, conditions_json, delivery_type, card_kind_id, card_count, template_id, fixed_content, external_api_url, external_api_payload_json, link_ttl_seconds, link_max_views, enabled) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [payload["name"], payload.get("account_id"), payload.get("product_id"), payload.get("sku_id"), payload.get("trigger_event", "order_paid"), payload.get("delay_seconds", 0), dumps(payload.get("conditions", {})), payload.get("delivery_type", "local_card"), payload.get("card_kind_id"), payload.get("card_count", 1), payload.get("template_id"), payload.get("fixed_content"), payload.get("external_api_url"), dumps(payload.get("external_api_payload", {})), payload.get("link_ttl_seconds"), payload.get("link_max_views"), 1 if payload.get("enabled", True) else 0],
        )
        return require_row(self.db, "delivery_rules", rule_id, "rule not found")

    def list_rules(self):
        return self.db.fetchall("SELECT * FROM delivery_rules ORDER BY id DESC")

    def render(self, template, context):
        content = template or ""
        for key, value in context.items():
            content = content.replace("{%s}" % key, "" if value is None else str(value))
        return content

    def preview(self, payload):
        template = payload.get("content")
        if payload.get("template_id"):
            template = require_row(self.db, "delivery_templates", payload["template_id"], "template not found")["content"]
        context = payload.get("context", {})
        return {"content": self.render(template, context)}

    def match_rule(self, order):
        params = [order["account_id"]]
        rows = self.db.fetchall(
            """
            SELECT * FROM delivery_rules
            WHERE enabled=1 AND (account_id IS NULL OR account_id=?)
            ORDER BY
              CASE WHEN sku_id IS NOT NULL AND sku_id=? THEN 0 WHEN product_id IS NOT NULL AND product_id=? THEN 1 ELSE 2 END,
              id ASC
            """,
            [order["account_id"], order.get("sku_id"), order.get("product_id")],
        )
        for row in rows:
            if row.get("sku_id") and row.get("sku_id") != order.get("sku_id"):
                continue
            if row.get("product_id") and row.get("product_id") != order.get("product_id"):
                continue
            return row
        return None

    def ensure_task_for_order(self, order_id):
        order = require_row(self.db, "orders", order_id, "order not found")
        if order.get("ignored"):
            return None
        rule = self.match_rule(order)
        if not rule:
            task_id = self._create_manual_task(order, "no delivery rule matched")
            return require_row(self.db, "delivery_tasks", task_id, "task not found")
        key = "%s:%s:%s" % (order["account_id"], order["remote_order_id"], rule["id"])
        existing = self.db.fetchone("SELECT * FROM delivery_tasks WHERE idempotency_key=?", [key])
        if existing:
            return existing
        task_id = self.db.execute(
            "INSERT INTO delivery_tasks(order_id, account_id, product_id, sku_id, rule_id, status, idempotency_key, scheduled_at) VALUES(?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
            [order_id, order["account_id"], order.get("product_id"), order.get("sku_id"), rule["id"], "pending", key],
        )
        self.db.execute("UPDATE orders SET delivery_status='pending', updated_at=CURRENT_TIMESTAMP WHERE id=? AND delivery_status='none'", [order_id])
        return require_row(self.db, "delivery_tasks", task_id, "task not found")

    def _create_manual_task(self, order, error):
        key = "%s:%s:manual" % (order["account_id"], order["remote_order_id"])
        existing = self.db.fetchone("SELECT * FROM delivery_tasks WHERE idempotency_key=?", [key])
        if existing:
            return existing["id"]
        task_id = self.db.execute(
            "INSERT INTO delivery_tasks(order_id, account_id, product_id, sku_id, status, idempotency_key, last_error) VALUES(?,?,?,?,?,?,?)",
            [order["id"], order["account_id"], order.get("product_id"), order.get("sku_id"), "manual_required", key, error],
        )
        self.db.execute("UPDATE orders SET delivery_status='manual_required', updated_at=CURRENT_TIMESTAMP WHERE id=?", [order["id"]])
        self.log(task_id, order["id"], "warning", error)
        return task_id

    def log(self, task_id, order_id, level, message, payload=None):
        self.db.execute("INSERT INTO delivery_logs(task_id, order_id, level, message, payload_json) VALUES(?,?,?,?,?)", [task_id, order_id, level, message, dumps(payload or {})])

    def _create_delivery_link(self, conn, task_id, order, content, rule):
        token = secrets.token_urlsafe(24)
        ttl = rule.get("link_ttl_seconds")
        expires_at = sqlite_time(datetime.utcnow() + timedelta(seconds=int(ttl))) if ttl else None
        max_views = int(rule.get("link_max_views") or 1)
        conn.execute(
            "INSERT INTO delivery_links(token, task_id, order_id, content_encrypted, max_views, expires_at) VALUES(?,?,?,?,?,?)",
            [token, task_id, order["id"], encrypt_text(content, self.settings.secret_key), max_views, expires_at],
        )
        base_url = getattr(self.settings, "public_base_url", "").rstrip("/")
        return "%s/api/v1/delivery/links/%s" % (base_url, token) if base_url else "/api/v1/delivery/links/%s" % token

    def _call_external_api(self, rule, order, task_id):
        if not rule.get("external_api_url"):
            raise AppError("EXTERNAL_API_URL_REQUIRED", "external api url is required")
        payload_template = loads(rule.get("external_api_payload_json"), {}) or {}
        payload = dict(payload_template)
        payload.setdefault("order_id", order.get("remote_order_id"))
        payload.setdefault("task_id", task_id)
        payload.setdefault("buyer_id", order.get("buyer_id"))
        payload.setdefault("product_id", order.get("product_id"))
        payload.setdefault("sku_id", order.get("sku_id"))
        if httpx is None:
            return {"ok": True, "offline": True, "payload": payload}
        try:
            with httpx.Client(timeout=10.0) as client:
                response = client.post(rule["external_api_url"], json=payload)
            if response.status_code >= 400:
                raise AppError("EXTERNAL_API_FAILED", "external api failed: %s" % response.text[:200], status_code=502)
            try:
                return response.json()
            except Exception:
                return {"text": response.text}
        except AppError:
            raise
        except Exception as exc:
            raise AppError("EXTERNAL_API_FAILED", str(exc), status_code=502)

    def read_link(self, token):
        with self.db.transaction() as conn:
            link = row_to_dict(conn.execute("SELECT * FROM delivery_links WHERE token=?", [token]).fetchone())
            if not link:
                raise NotFoundError("delivery link not found")
            if link["status"] != "active":
                raise AppError("DELIVERY_LINK_INACTIVE", "delivery link is not active", status_code=410)
            if link.get("expires_at") and link["expires_at"] <= sqlite_time():
                conn.execute("UPDATE delivery_links SET status='expired', updated_at=CURRENT_TIMESTAMP WHERE id=?", [link["id"]])
                raise AppError("DELIVERY_LINK_EXPIRED", "delivery link has expired", status_code=410)
            if link["view_count"] >= link["max_views"]:
                conn.execute("UPDATE delivery_links SET status='used', updated_at=CURRENT_TIMESTAMP WHERE id=?", [link["id"]])
                raise AppError("DELIVERY_LINK_USED", "delivery link view limit reached", status_code=410)
            view_count = link["view_count"] + 1
            status = "used" if view_count >= link["max_views"] else "active"
            conn.execute("UPDATE delivery_links SET view_count=?, status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [view_count, status, link["id"]])
        return {"token": token, "content": decrypt_text(link["content_encrypted"], self.settings.secret_key), "view_count": view_count, "max_views": link["max_views"], "status": status, "expires_at": link.get("expires_at")}

    def _ensure_chat_session(self, conn, order):
        remote_session_id = "order_%s" % order["remote_order_id"]
        conn.execute(
            "INSERT OR IGNORE INTO chat_sessions(account_id, remote_session_id, buyer_id, buyer_name, product_id, title) VALUES(?,?,?,?,?,?)",
            [order["account_id"], remote_session_id, order.get("buyer_id"), order.get("buyer_name"), order.get("product_id"), order.get("title")],
        )
        return conn.execute("SELECT * FROM chat_sessions WHERE account_id=? AND remote_session_id=?", [order["account_id"], remote_session_id]).fetchone()

    def process_task(self, task_id):
        with self.db.transaction() as conn:
            task = row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            if not task:
                raise NotFoundError("task not found")
            if task["status"] == "delivered":
                return task
            order = row_to_dict(conn.execute("SELECT * FROM orders WHERE id=?", [task["order_id"]]).fetchone())
            if not order:
                raise NotFoundError("order not found")
            if order.get("risk_flag") or order.get("status") in ("refunding", "closed"):
                conn.execute("UPDATE delivery_tasks SET status='manual_required', last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", ["order is risky or refunding", task_id])
                conn.execute("UPDATE orders SET delivery_status='manual_required', updated_at=CURRENT_TIMESTAMP WHERE id=?", [order["id"]])
                return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            if order.get("delivery_status") == "delivered":
                conn.execute("UPDATE delivery_tasks SET status='delivered', delivered_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
                return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            rule = row_to_dict(conn.execute("SELECT * FROM delivery_rules WHERE id=?", [task["rule_id"]]).fetchone()) if task.get("rule_id") else None
            if not rule:
                conn.execute("UPDATE delivery_tasks SET status='manual_required', last_error='missing delivery rule', updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
                return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            conn.execute("UPDATE delivery_tasks SET status='sending', attempt_count=attempt_count+1, updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
            cards = []
            card_values = []
            try:
                if rule["delivery_type"] in ("local_card", "one_time_link"):
                    cards = self.card_service.allocate_cards(conn, rule["card_kind_id"], rule["card_count"], task_id)
                    card_values = [decrypt_text(card["content_encrypted"], self.settings.secret_key) for card in cards]
                elif rule["delivery_type"] in ("fixed_text", "fixed_link", "mixed"):
                    card_values = []
                elif rule["delivery_type"] == "external_api":
                    external_result = self._call_external_api(rule, order, task_id)
                    if isinstance(external_result, dict):
                        card_values = [external_result.get("card") or external_result.get("content") or dumps(external_result)]
                    else:
                        card_values = [str(external_result)]
                else:
                    conn.execute("UPDATE delivery_tasks SET status='manual_required', last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", ["unsupported delivery type", task_id])
                    return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            except AppError as exc:
                conn.execute("UPDATE delivery_tasks SET status='manual_required', last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [exc.message, task_id])
                conn.execute("UPDATE orders SET delivery_status='manual_required', updated_at=CURRENT_TIMESTAMP WHERE id=?", [order["id"]])
                conn.execute("INSERT INTO delivery_logs(task_id, order_id, level, message, payload_json) VALUES(?,?,?,?,?)", [task_id, order["id"], "error", exc.message, dumps({"code": exc.code})])
                return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())
            template = None
            if rule.get("template_id"):
                tpl = row_to_dict(conn.execute("SELECT * FROM delivery_templates WHERE id=?", [rule["template_id"]]).fetchone())
                template = tpl and tpl["content"]
            if not template:
                default_content = "Your order {order_id} is delivered: {delivery_link}" if rule["delivery_type"] == "one_time_link" else "Your order {order_id} is delivered: {card_content}"
                template = rule.get("fixed_content") or default_content
            product = row_to_dict(conn.execute("SELECT * FROM products WHERE id=?", [order.get("product_id")]).fetchone()) if order.get("product_id") else {}
            sku = row_to_dict(conn.execute("SELECT * FROM product_skus WHERE id=?", [order.get("sku_id")]).fetchone()) if order.get("sku_id") else {}
            if rule["delivery_type"] == "one_time_link":
                card_content = "\n".join(card_values)
                link_url = self._create_delivery_link(conn, task_id, order, card_content, rule)
            else:
                link_url = ""
            context = {
                "buyer_name": order.get("buyer_name") or "",
                "order_id": order.get("remote_order_id"),
                "product_title": order.get("title") or (product or {}).get("title"),
                "sku_name": (sku or {}).get("name") or "",
                "card_content": "\n".join(card_values),
                "card_1": card_values[0] if len(card_values) > 0 else "",
                "card_2": card_values[1] if len(card_values) > 1 else "",
                "external_result": card_values[0] if card_values else "",
                "delivery_link": link_url,
                "now": now_iso(),
            }
            message = self.render(template, context)
            session = self._ensure_chat_session(conn, order)
            conn.execute(
                "INSERT INTO messages(session_id, account_id, direction, content_type, content, raw_payload_json) VALUES(?,?,?,?,?,?)",
                [session["id"], order["account_id"], "out", "text", message, dumps({"source": "delivery", "task_id": task_id})],
            )
            self.card_service.mark_delivered(conn, cards, order_id=order["id"])
            conn.execute("UPDATE delivery_tasks SET status='delivered', last_error=NULL, delivered_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
            conn.execute("UPDATE orders SET delivery_status='delivered', updated_at=CURRENT_TIMESTAMP WHERE id=?", [order["id"]])
            conn.execute("INSERT INTO delivery_logs(task_id, order_id, level, message, payload_json) VALUES(?,?,?,?,?)", [task_id, order["id"], "info", "delivery success", dumps({"message": message})])
            return row_to_dict(conn.execute("SELECT * FROM delivery_tasks WHERE id=?", [task_id]).fetchone())

    def retry(self, task_id):
        task = require_row(self.db, "delivery_tasks", task_id, "task not found")
        if task["status"] == "delivered":
            return task
        self.db.execute("UPDATE delivery_tasks SET status='retrying', updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
        return self.process_task(task_id)

    def manual_complete(self, task_id, note="manual complete"):
        task = require_row(self.db, "delivery_tasks", task_id, "task not found")
        self.db.execute("UPDATE delivery_tasks SET status='delivered', last_error=NULL, delivered_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [task_id])
        self.db.execute("UPDATE orders SET delivery_status='delivered', updated_at=CURRENT_TIMESTAMP WHERE id=?", [task["order_id"]])
        self.log(task_id, task["order_id"], "info", note)
        return require_row(self.db, "delivery_tasks", task_id, "task not found")

    def list_tasks(self, status=None):
        if status:
            return self.db.fetchall("SELECT * FROM delivery_tasks WHERE status=? ORDER BY id DESC", [status])
        return self.db.fetchall("SELECT * FROM delivery_tasks ORDER BY id DESC")

    def logs(self, task_id=None):
        if task_id:
            return self.db.fetchall("SELECT * FROM delivery_logs WHERE task_id=? ORDER BY id DESC", [task_id])
        return self.db.fetchall("SELECT * FROM delivery_logs ORDER BY id DESC")


class OrderService(BaseService):
    def upsert_order(self, payload):
        account_id = payload["account_id"]
        require_row(self.db, "xianyu_accounts", account_id, "account not found")
        product_id = payload.get("product_id")
        sku_id = payload.get("sku_id")
        if not product_id and payload.get("remote_item_id"):
            product = self.db.fetchone("SELECT * FROM products WHERE account_id=? AND remote_item_id=?", [account_id, payload.get("remote_item_id")])
            product_id = product and product["id"]
        if not sku_id and payload.get("remote_sku_id"):
            sku = self.db.fetchone("SELECT * FROM product_skus WHERE remote_sku_id=?", [payload.get("remote_sku_id")])
            sku_id = sku and sku["id"]
        existing = self.db.fetchone("SELECT * FROM orders WHERE account_id=? AND remote_order_id=?", [account_id, payload["remote_order_id"]])
        if existing:
            remote_item_id = payload.get("remote_item_id", existing.get("remote_item_id"))
            remote_sku_id = payload.get("remote_sku_id", existing.get("remote_sku_id"))
            product_id = product_id if product_id is not None else existing.get("product_id")
            sku_id = sku_id if sku_id is not None else existing.get("sku_id")
            self.db.execute(
                "UPDATE orders SET remote_item_id=?, remote_sku_id=?, product_id=?, sku_id=?, buyer_id=?, buyer_name=?, title=?, amount=?, status=?, raw_payload_json=?, paid_at=COALESCE(?, paid_at), updated_at=CURRENT_TIMESTAMP WHERE id=?",
                [remote_item_id, remote_sku_id, product_id, sku_id, payload.get("buyer_id", existing.get("buyer_id")), payload.get("buyer_name", existing.get("buyer_name")), payload.get("title", existing.get("title")), payload.get("amount", existing.get("amount", 0)), payload.get("status", existing["status"]), dumps(payload), payload.get("paid_at"), existing["id"]],
            )
            return require_row(self.db, "orders", existing["id"], "order not found")
        order_id = self.db.execute(
            "INSERT INTO orders(account_id, remote_order_id, remote_item_id, remote_sku_id, product_id, sku_id, buyer_id, buyer_name, title, amount, status, raw_payload_json, paid_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [account_id, payload["remote_order_id"], payload.get("remote_item_id"), payload.get("remote_sku_id"), product_id, sku_id, payload.get("buyer_id"), payload.get("buyer_name"), payload.get("title"), payload.get("amount", 0), payload.get("status", "wait_pay"), dumps(payload), payload.get("paid_at")],
        )
        return require_row(self.db, "orders", order_id, "order not found")

    def list(self, account_id=None, status=None):
        sql = "SELECT * FROM orders WHERE 1=1"
        params = []
        if account_id:
            sql += " AND account_id=?"
            params.append(account_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC"
        return self.db.fetchall(sql, params)

    def inspect(self, order_id):
        order = require_row(self.db, "orders", order_id, "order not found")
        issues = []
        if order["status"] not in ("paid", "wait_deliver"):
            issues.append("order is not paid")
        if order["risk_flag"]:
            issues.append("order is marked risky")
        rule = DeliveryService(self.db, self.settings, self.adapter).match_rule(order)
        if not rule:
            issues.append("no delivery rule")
        return {"order": order, "can_deliver": not issues, "issues": issues, "rule": rule}

    def mark_risk(self, order_id, risk=True):
        require_row(self.db, "orders", order_id, "order not found")
        self.db.execute("UPDATE orders SET risk_flag=?, delivery_status=CASE WHEN ?=1 THEN 'manual_required' ELSE delivery_status END, updated_at=CURRENT_TIMESTAMP WHERE id=?", [1 if risk else 0, 1 if risk else 0, order_id])
        return require_row(self.db, "orders", order_id, "order not found")

    def ignore(self, order_id):
        require_row(self.db, "orders", order_id, "order not found")
        self.db.execute("UPDATE orders SET ignored=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", [order_id])
        return require_row(self.db, "orders", order_id, "order not found")


class ReplyService(BaseService):
    def create_rule(self, payload):
        rule_id = self.db.execute(
            "INSERT INTO reply_rules(account_id, product_id, name, match_type, keywords_json, reply_type, reply_content, priority, enabled) VALUES(?,?,?,?,?,?,?,?,?)",
            [payload.get("account_id"), payload.get("product_id"), payload["name"], payload.get("match_type", "keyword"), dumps(payload.get("keywords", [])), payload.get("reply_type", "text"), payload.get("reply_content", ""), payload.get("priority", 100), 1 if payload.get("enabled", True) else 0],
        )
        return require_row(self.db, "reply_rules", rule_id, "reply rule not found")

    def list_rules(self):
        return self.db.fetchall("SELECT * FROM reply_rules ORDER BY priority ASC, id DESC")

    def test(self, payload):
        text = payload.get("text", "")
        account_id = payload.get("account_id")
        product_id = payload.get("product_id")
        rows = self.db.fetchall(
            "SELECT * FROM reply_rules WHERE enabled=1 ORDER BY priority ASC, id ASC"
        )
        for row in rows:
            if row.get("account_id") and account_id and row["account_id"] != account_id:
                continue
            if row.get("product_id") and product_id and row["product_id"] != product_id:
                continue
            keywords = loads(row.get("keywords_json"), []) or []
            matched = False
            if row["match_type"] in ("keyword", "contains"):
                matched = any(k in text for k in keywords)
            elif row["match_type"] == "regex":
                matched = any(re.search(k, text) for k in keywords)
            elif row["match_type"] == "ai":
                matched = True
            if matched:
                return {"matched": True, "rule": row, "reply": row["reply_content"]}
        default_reply = self.db.fetchone("SELECT value FROM settings WHERE key='reply.default'")
        return {"matched": False, "rule": None, "reply": default_reply["value"] if default_reply else None}

    async def auto_reply(self, message_id):
        message = require_row(self.db, "messages", message_id, "message not found")
        if message["direction"] != "in" or message["content_type"] != "text":
            return None
        session = require_row(self.db, "chat_sessions", message["session_id"], "session not found")
        if session.get("manual_takeover"):
            return None
        matched = self.test({"text": message["content"], "account_id": message["account_id"], "product_id": session.get("product_id")})
        reply = matched.get("reply")
        if not reply:
            return None
        sent = await ChatService(self.db, self.settings, self.adapter).send_text(session["id"], reply)
        self.db.execute("INSERT INTO open_logs(action, request_json, response_json) VALUES(?,?,?)", ["reply.auto", dumps({"message_id": message_id, "rule_id": matched.get("rule") and matched["rule"].get("id")}), dumps(sent)])
        return {"matched": matched, "message": sent}

    def save_default(self, content):
        self.db.execute("INSERT INTO settings(key, value) VALUES('reply.default', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP", [content])
        return {"reply": content}

    def save_ai_config(self, payload):
        self.db.execute("INSERT INTO settings(key, value) VALUES('reply.ai_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP", [dumps(payload)])
        return payload


class OpenService(BaseService):
    def create_api_key(self, payload):
        key_id = payload.get("key_id") or "xak_" + secrets.token_urlsafe(12)
        secret = payload.get("secret") or secrets.token_urlsafe(32)
        api_key_id = self.db.execute(
            "INSERT INTO open_api_keys(name, key_id, secret_encrypted, scopes_json, ip_whitelist_json, enabled) VALUES(?,?,?,?,?,?)",
            [payload["name"], key_id, encrypt_text(secret, self.settings.secret_key), dumps(payload.get("scopes", [])), dumps(payload.get("ip_whitelist", [])), 1 if payload.get("enabled", True) else 0],
        )
        row = require_row(self.db, "open_api_keys", api_key_id, "api key not found")
        row["secret"] = secret
        row.pop("secret_encrypted", None)
        return row

    def list_api_keys(self):
        rows = self.db.fetchall("SELECT * FROM open_api_keys ORDER BY id DESC")
        for row in rows:
            row.pop("secret_encrypted", None)
        return rows

    def requires_auth(self):
        row = self.db.fetchone("SELECT COUNT(*) AS count FROM open_api_keys WHERE enabled=1")
        return bool(row and row["count"])

    def set_api_key_enabled(self, key_id, enabled):
        row = self.db.fetchone("SELECT * FROM open_api_keys WHERE key_id=?", [key_id])
        if not row:
            raise NotFoundError("api key not found")
        self.db.execute("UPDATE open_api_keys SET enabled=?, updated_at=CURRENT_TIMESTAMP WHERE key_id=?", [1 if enabled else 0, key_id])
        return self.db.fetchone("SELECT id, name, key_id, scopes_json, ip_whitelist_json, enabled, created_at, updated_at FROM open_api_keys WHERE key_id=?", [key_id])

    def verify_api_request(self, key_id, timestamp, body, signature, ip=None, scope=None):
        row = self.db.fetchone("SELECT * FROM open_api_keys WHERE key_id=? AND enabled=1", [key_id])
        if not row:
            raise AppError("OPEN_API_KEY_INVALID", "open api key is invalid", status_code=401)
        try:
            ts = int(timestamp)
        except Exception:
            raise AppError("OPEN_API_TIMESTAMP_INVALID", "open api timestamp is invalid", status_code=401)
        if abs(int(time.time()) - ts) > 300:
            raise AppError("OPEN_API_TIMESTAMP_EXPIRED", "open api timestamp is expired", status_code=401)
        whitelist = loads(row.get("ip_whitelist_json"), []) or []
        if whitelist and ip not in whitelist:
            raise AppError("OPEN_API_IP_DENIED", "open api ip is not allowed", status_code=403)
        scopes = loads(row.get("scopes_json"), []) or []
        if scope and scopes and scope not in scopes:
            raise AppError("OPEN_API_SCOPE_DENIED", "open api scope is not allowed", status_code=403)
        secret = decrypt_text(row["secret_encrypted"], self.settings.secret_key)
        normalized = signature[7:] if signature and signature.startswith("sha256=") else signature
        if not verify_signature(secret, timestamp, body or "", normalized):
            raise AppError("OPEN_API_SIGNATURE_INVALID", "open api signature is invalid", status_code=401)
        return {"ok": True, "key_id": key_id, "scope": scope}

    def create_webhook(self, payload):
        webhook_id = self.db.execute(
            "INSERT INTO webhooks(name, url, secret, events_json, enabled) VALUES(?,?,?,?,?)",
            [payload["name"], payload["url"], payload.get("secret"), dumps(payload.get("events", [])), 1 if payload.get("enabled", True) else 0],
        )
        return require_row(self.db, "webhooks", webhook_id, "webhook not found")

    def list_webhooks(self):
        return self.db.fetchall("SELECT * FROM webhooks ORDER BY id DESC")

    def logs(self):
        return self.db.fetchall("SELECT * FROM open_logs ORDER BY id DESC")

    def stock_sync(self, payload):
        self.db.execute("INSERT INTO open_logs(action, request_json, response_json) VALUES(?,?,?)", ["stock.sync", dumps(payload), dumps({"ok": True})])
        return {"ok": True, "received": payload}

    def emit_event(self, event, payload):
        webhooks = self.db.fetchall("SELECT * FROM webhooks WHERE enabled=1")
        matched = []
        for webhook in webhooks:
            events = loads(webhook.get("events_json"), []) or []
            if not events or event in events:
                item = {"webhook_id": webhook["id"], "url": webhook["url"], "event": event, "status": "queued"}
                if getattr(self.settings, "webhook_dispatch_enabled", False):
                    result = WebhookDispatcher(getattr(self.settings, "webhook_timeout_seconds", 5.0)).dispatch(webhook, event, payload)
                    item.update(result)
                matched.append(item)
        status = "success" if all(item.get("status") != "failed" for item in matched) else "failed"
        self.db.execute("INSERT INTO open_logs(action, request_json, response_json, status) VALUES(?,?,?,?)", ["webhook.emit", dumps({"event": event, "payload": payload}), dumps({"matched": matched}), status])
        return {"event": event, "matched": matched}


class RefundService(BaseService):
    def upsert(self, payload):
        refund_id = self.db.execute(
            "INSERT INTO refunds(account_id, order_id, remote_refund_id, status, reason, raw_payload_json) VALUES(?,?,?,?,?,?)",
            [payload["account_id"], payload.get("order_id"), payload.get("remote_refund_id"), payload["status"], payload.get("reason"), dumps(payload)],
        )
        if payload.get("order_id") and payload["status"] in ("refunding", "returning", "dispute"):
            self.db.execute("UPDATE orders SET status='refunding', delivery_status=CASE WHEN delivery_status='delivered' THEN delivery_status ELSE 'manual_required' END WHERE id=?", [payload["order_id"]])
        return require_row(self.db, "refunds", refund_id, "refund not found")

    def list(self, account_id=None):
        if account_id:
            return self.db.fetchall("SELECT * FROM refunds WHERE account_id=? ORDER BY id DESC", [account_id])
        return self.db.fetchall("SELECT * FROM refunds ORDER BY id DESC")


class WarehouseService(BaseService):
    def create_source(self, payload):
        source_id = self.db.execute(
            "INSERT INTO warehouse_sources(name, contact, metadata_json) VALUES(?,?,?)",
            [payload["name"], payload.get("contact"), dumps(payload.get("metadata", {}))],
        )
        return require_row(self.db, "warehouse_sources", source_id, "warehouse source not found")

    def list_sources(self):
        rows = self.db.fetchall("SELECT * FROM warehouse_sources ORDER BY id DESC")
        for row in rows:
            row["metadata"] = loads(row.pop("metadata_json"), {})
        return rows

    def create_record(self, payload):
        if payload.get("source_id"):
            require_row(self.db, "warehouse_sources", payload["source_id"], "warehouse source not found")
        if payload.get("kind_id"):
            require_row(self.db, "card_kinds", payload["kind_id"], "card kind not found")
        if payload.get("batch_id"):
            require_row(self.db, "card_batches", payload["batch_id"], "card batch not found")
        record_id = self.db.execute(
            "INSERT INTO warehouse_records(source_id, kind_id, batch_id, record_type, quantity, amount, remark, payload_json) VALUES(?,?,?,?,?,?,?,?)",
            [payload.get("source_id"), payload.get("kind_id"), payload.get("batch_id"), payload["record_type"], payload.get("quantity", 0), payload.get("amount", 0), payload.get("remark"), dumps(payload.get("payload", {}))],
        )
        return require_row(self.db, "warehouse_records", record_id, "warehouse record not found")

    def list_records(self, kind_id=None, source_id=None):
        sql = "SELECT * FROM warehouse_records WHERE 1=1"
        params = []
        if kind_id:
            sql += " AND kind_id=?"
            params.append(kind_id)
        if source_id:
            sql += " AND source_id=?"
            params.append(source_id)
        sql += " ORDER BY id DESC"
        rows = self.db.fetchall(sql, params)
        for row in rows:
            row["payload"] = loads(row.pop("payload_json"), {})
        return rows


class MerchantService(BaseService):
    def account_service(self):
        return AccountService(self.db, self.settings, self.adapter)

    def product_service(self):
        return ProductService(self.db, self.settings, self.adapter)

    def card_service(self):
        return CardService(self.db, self.settings, self.adapter)

    def delivery_service(self):
        return DeliveryService(self.db, self.settings, self.adapter)

    def order_service(self):
        return OrderService(self.db, self.settings, self.adapter)

    def reply_service(self):
        return ReplyService(self.db, self.settings, self.adapter)

    def ensure_account(self, payload):
        accounts = self.account_service().list(status="active")
        account = accounts[0] if accounts else None
        if not account:
            account = self.account_service().create({
                "name": payload.get("name") or payload.get("nickname") or "main-store",
                "nickname": payload.get("nickname"),
                "status": "disabled",
            })
        if payload.get("cookie"):
            account = self.account_service().import_cookie(account["id"], payload["cookie"])
        if payload.get("enable", True):
            account = self.account_service().set_status(account["id"], "active")
        return account

    def setup_defaults(self, payload=None):
        payload = payload or {}
        if payload.get("default_reply"):
            self.reply_service().save_default(payload["default_reply"])
        reply_rules = []
        for item in payload.get("reply_rules", []):
            reply_rules.append(self.reply_service().create_rule(item))
        jobs = []
        account_id = payload.get("account_id")
        if payload.get("create_jobs", True):
            existing = self.db.fetchall("SELECT * FROM scheduler_jobs WHERE job_type IN ('order_sync','message_poll','product_sync')")
            existing_types = {row["job_type"] for row in existing}
            defaults = [
                ("Order sync", "order_sync", 60),
                ("Message poll", "message_poll", 30),
                ("Product sync", "product_sync", 300),
            ]
            for name, job_type, interval in defaults:
                if job_type not in existing_types:
                    jobs.append(SystemService(self.db, self.settings, self.adapter).create_job({
                        "name": name,
                        "job_type": job_type,
                        "account_id": account_id,
                        "interval_seconds": interval,
                    }))
        return {"reply_rules": reply_rules, "jobs": jobs}

    async def create_auto_delivery_product(self, payload):
        account_id = payload.get("account_id")
        if not account_id:
            account = self.ensure_account({"name": payload.get("account_name", "main-store")})
            account_id = account["id"]
        cards = payload.get("cards") or []
        title = payload["title"]
        price = payload.get("price", 0)
        sku_name = payload.get("sku_name", "默认规格")
        card_kind_name = payload.get("card_kind_name") or title
        template = self.product_service().create_template({
            "account_id": account_id,
            "name": payload.get("template_name") or title,
            "title": title,
            "description": payload.get("description", "自动发货商品"),
            "price": price,
            "images": payload.get("images", []),
            "attrs": payload.get("attrs", {}),
        })
        product = await self.product_service().publish({"account_id": account_id, "template_id": template["id"]})
        kind = self.card_service().create_kind({
            "name": card_kind_name,
            "description": payload.get("card_kind_description", ""),
            "low_stock_threshold": payload.get("low_stock_threshold", 5),
        })
        imported = {"imported": 0, "skipped": 0}
        if cards:
            imported = self.card_service().import_cards({
                "kind_id": kind["id"],
                "batch_name": payload.get("batch_name", "初始导入"),
                "cards": cards,
            })
        sku = self.product_service().create_sku({
            "product_id": product["id"],
            "name": sku_name,
            "price": price,
            "stock": payload.get("stock", len(cards)),
            "remote_sku_id": payload.get("remote_sku_id"),
            "card_kind_id": kind["id"],
        })
        delivery_type = payload.get("delivery_type", "local_card")
        template_content = payload.get("delivery_message") or "您好，订单 {order_id} 已自动发货：\n{card_content}"
        if delivery_type == "one_time_link":
            template_content = payload.get("delivery_message") or "您好，订单 {order_id} 已自动发货，请打开链接查看：{delivery_link}"
        delivery_template = self.delivery_service().create_template({"name": "%s发货模板" % title, "content": template_content})
        rule = self.delivery_service().create_rule({
            "name": "%s自动发货" % title,
            "account_id": account_id,
            "product_id": product["id"],
            "sku_id": sku["id"],
            "delivery_type": delivery_type,
            "card_kind_id": kind["id"],
            "card_count": payload.get("card_count", 1),
            "template_id": delivery_template["id"],
            "link_ttl_seconds": payload.get("link_ttl_seconds"),
            "link_max_views": payload.get("link_max_views"),
            "external_api_url": payload.get("external_api_url"),
            "external_api_payload": payload.get("external_api_payload", {}),
        })
        return {
            "account_id": account_id,
            "template": template,
            "product": product,
            "sku": sku,
            "card_kind": kind,
            "card_import": imported,
            "delivery_template": delivery_template,
            "delivery_rule": rule,
            "next_step": "向 /api/v1/merchant/orders/test-paid 提交测试订单，确认自动发货结果。",
        }

    def import_inventory(self, payload):
        kind_id = payload.get("kind_id")
        if not kind_id:
            kind = self.card_service().create_kind({
                "name": payload["card_kind_name"],
                "description": payload.get("description", ""),
                "low_stock_threshold": payload.get("low_stock_threshold", 5),
            })
            kind_id = kind["id"]
        else:
            kind = require_row(self.db, "card_kinds", kind_id, "card kind not found")
        source = None
        if payload.get("source_name"):
            source = WarehouseService(self.db, self.settings, self.adapter).create_source({"name": payload["source_name"], "contact": payload.get("source_contact")})
        imported = self.card_service().import_cards({
            "kind_id": kind_id,
            "batch_name": payload.get("batch_name", "商家导入"),
            "cards": payload.get("cards", []),
        })
        if source:
            WarehouseService(self.db, self.settings, self.adapter).create_record({
                "source_id": source["id"],
                "kind_id": kind_id,
                "batch_id": imported["batch_id"],
                "record_type": "purchase",
                "quantity": imported["imported"],
                "amount": payload.get("amount", 0),
                "remark": payload.get("remark"),
            })
        return {"card_kind": kind, "source": source, "import": imported, "stock": self.card_service().stock(kind_id)}

    def pending_work(self):
        return {
            "manual_delivery_tasks": self.db.fetchall("SELECT * FROM delivery_tasks WHERE status='manual_required' ORDER BY id DESC LIMIT 50"),
            "risky_orders": self.db.fetchall("SELECT * FROM orders WHERE risk_flag=1 ORDER BY id DESC LIMIT 50"),
            "refunding_orders": self.db.fetchall("SELECT * FROM orders WHERE status='refunding' ORDER BY id DESC LIMIT 50"),
            "low_stock": StatsService(self.db, self.settings, self.adapter).low_stock(),
        }

    def operations_summary(self):
        return {
            "dashboard": StatsService(self.db, self.settings, self.adapter).dashboard(),
            "pending": self.pending_work(),
            "accounts": self.account_service().list(),
            "products": self.product_service().list_products(),
            "card_kinds": self.card_service().list_kinds(),
        }

    def test_paid_order(self, payload):
        account_id = payload["account_id"]
        product_id = payload.get("product_id")
        sku_id = payload.get("sku_id")
        if not product_id and sku_id:
            sku = require_row(self.db, "product_skus", sku_id, "sku not found")
            product_id = sku["product_id"]
        product = require_row(self.db, "products", product_id, "product not found") if product_id else None
        order = self.order_service().upsert_order({
            "account_id": account_id,
            "remote_order_id": payload.get("remote_order_id") or "TEST-%s" % int(time.time()),
            "product_id": product_id,
            "sku_id": sku_id,
            "buyer_id": payload.get("buyer_id", "test-buyer"),
            "buyer_name": payload.get("buyer_name", "测试买家"),
            "title": payload.get("title") or (product and product.get("title")),
            "amount": payload.get("amount", product.get("price") if product else 0),
            "status": "paid",
            "paid_at": now_iso(),
        })
        task = self.delivery_service().ensure_task_for_order(order["id"])
        if task and task["status"] in ("pending", "retrying"):
            task = self.delivery_service().process_task(task["id"])
        messages = []
        sessions = self.db.fetchall("SELECT * FROM chat_sessions WHERE account_id=? ORDER BY id DESC LIMIT 5", [account_id])
        if sessions:
            messages = self.db.fetchall("SELECT * FROM messages WHERE session_id=? ORDER BY id ASC", [sessions[0]["id"]])
        return {"order": order, "delivery_task": task, "messages": messages}


class StatsService(BaseService):
    def dashboard(self):
        def scalar(sql, params=None):
            row = self.db.fetchone(sql, params or [])
            return list(row.values())[0] if row else 0

        return {
            "accounts": {
                "total": scalar("SELECT COUNT(*) AS c FROM xianyu_accounts"),
                "active": scalar("SELECT COUNT(*) AS c FROM xianyu_accounts WHERE status='active'"),
                "expired": scalar("SELECT COUNT(*) AS c FROM xianyu_accounts WHERE status='expired'"),
            },
            "products": {
                "total": scalar("SELECT COUNT(*) AS c FROM products"),
                "on_sale": scalar("SELECT COUNT(*) AS c FROM products WHERE status='on_sale'"),
                "down": scalar("SELECT COUNT(*) AS c FROM products WHERE status='down'"),
            },
            "orders": {
                "total": scalar("SELECT COUNT(*) AS c FROM orders"),
                "paid": scalar("SELECT COUNT(*) AS c FROM orders WHERE status IN ('paid','wait_deliver')"),
                "delivered": scalar("SELECT COUNT(*) AS c FROM orders WHERE delivery_status='delivered'"),
                "manual_required": scalar("SELECT COUNT(*) AS c FROM orders WHERE delivery_status='manual_required'"),
            },
            "cards": {
                "unused": scalar("SELECT COUNT(*) AS c FROM card_keys WHERE status='unused'"),
                "delivered": scalar("SELECT COUNT(*) AS c FROM card_keys WHERE status='delivered'"),
                "locked": scalar("SELECT COUNT(*) AS c FROM card_keys WHERE status='locked'"),
            },
            "delivery": {
                "tasks": scalar("SELECT COUNT(*) AS c FROM delivery_tasks"),
                "failed_or_manual": scalar("SELECT COUNT(*) AS c FROM delivery_tasks WHERE status IN ('failed','manual_required')"),
            },
        }

    def low_stock(self):
        rows = self.db.fetchall(
            """
            SELECT ck.id, ck.name, ck.low_stock_threshold,
                   COALESCE(SUM(CASE WHEN c.status='unused' THEN 1 ELSE 0 END), 0) AS unused
            FROM card_kinds ck
            LEFT JOIN card_keys c ON c.kind_id=ck.id
            WHERE ck.status='active'
            GROUP BY ck.id
            HAVING unused <= ck.low_stock_threshold
            ORDER BY unused ASC, ck.id ASC
            """
        )
        return rows


class SystemService(BaseService):
    def get_settings(self):
        rows = self.db.fetchall("SELECT key, value, updated_at FROM settings ORDER BY key ASC")
        result = {}
        for row in rows:
            result[row["key"]] = {"value": loads(row["value"], row["value"]), "updated_at": row["updated_at"]}
        return result

    def save_settings(self, payload):
        with self.db.transaction() as conn:
            for key, value in payload.items():
                conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP", [key, dumps(value) if isinstance(value, (dict, list, bool, int, float)) else str(value)])
        return self.get_settings()

    def create_backup(self, target_path=None):
        backup_dir = "backups"
        os.makedirs(backup_dir, exist_ok=True)
        target_path = target_path or os.path.join(backup_dir, "xianyu_auto_%s.db" % datetime.utcnow().strftime("%Y%m%d%H%M%S"))
        shutil.copy2(self.db.path, target_path)
        self.audit("system.backup", "backup", target_path)
        return {"path": target_path}

    def restore_backup(self, source_path):
        if not os.path.exists(source_path):
            raise NotFoundError("backup file not found")
        shutil.copy2(source_path, self.db.path)
        self.db.init_schema()
        self.audit("system.restore", "backup", source_path)
        return {"restored": True, "path": source_path}

    def create_job(self, payload):
        job_id = self.db.execute(
            "INSERT INTO scheduler_jobs(name, job_type, account_id, cron, interval_seconds, payload_json, enabled, next_run_at) VALUES(?,?,?,?,?,?,?,?)",
            [payload["name"], payload["job_type"], payload.get("account_id"), payload.get("cron"), payload.get("interval_seconds"), dumps(payload.get("payload", {})), 1 if payload.get("enabled", True) else 0, payload.get("next_run_at")],
        )
        return require_row(self.db, "scheduler_jobs", job_id, "job not found")

    def list_jobs(self):
        return self.db.fetchall("SELECT * FROM scheduler_jobs ORDER BY id DESC")

    def set_job_enabled(self, job_id, enabled):
        require_row(self.db, "scheduler_jobs", job_id, "job not found")
        self.db.execute("UPDATE scheduler_jobs SET enabled=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [1 if enabled else 0, job_id])
        return require_row(self.db, "scheduler_jobs", job_id, "job not found")

    def run_job_started(self, job_id):
        require_row(self.db, "scheduler_jobs", job_id, "job not found")
        self.db.execute("UPDATE scheduler_jobs SET last_run_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?", [job_id])
        return require_row(self.db, "scheduler_jobs", job_id, "job not found")

    def run_job_finished(self, job_id, result):
        job = require_row(self.db, "scheduler_jobs", job_id, "job not found")
        next_run_at = None
        if job.get("interval_seconds"):
            from datetime import timedelta

            next_run_at = (datetime.utcnow() + timedelta(seconds=int(job["interval_seconds"]))).replace(microsecond=0).isoformat() + "Z"
        payload = loads(job.get("payload_json"), {}) or {}
        payload["last_result"] = result
        self.db.execute("UPDATE scheduler_jobs SET payload_json=?, next_run_at=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", [dumps(payload), next_run_at, job_id])
        return require_row(self.db, "scheduler_jobs", job_id, "job not found")
