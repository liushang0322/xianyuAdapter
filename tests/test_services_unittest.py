import asyncio
import os
import tempfile
import unittest

from app.adapters.xianyu import LocalXianyuAdapter
from app.core.config import Settings
from app.core.database import Database
from app.scheduler import BackgroundScheduler
from app.services import AccountService, CardService, ChatService, DeliveryService, MerchantService, OpenService, OrderService, ProductService, ReplyService, StatsService, SystemService, WarehouseService
from app.webhooks import WebhookDispatcher, canonical_json, sign_webhook
from app.core.security import sign_payload


class ServiceFlowTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.settings = Settings.from_env(db_path=self.path)
        self.db = Database(self.path)
        self.adapter = LocalXianyuAdapter()
        self.accounts = AccountService(self.db, self.settings, self.adapter)
        self.products = ProductService(self.db, self.settings, self.adapter)
        self.cards = CardService(self.db, self.settings, self.adapter)
        self.delivery = DeliveryService(self.db, self.settings, self.adapter)
        self.orders = OrderService(self.db, self.settings, self.adapter)
        self.replies = ReplyService(self.db, self.settings, self.adapter)
        self.chats = ChatService(self.db, self.settings, self.adapter)
        self.stats = StatsService(self.db, self.settings, self.adapter)
        self.system = SystemService(self.db, self.settings, self.adapter)
        self.open = OpenService(self.db, self.settings, self.adapter)
        self.warehouse = WarehouseService(self.db, self.settings, self.adapter)
        self.merchant = MerchantService(self.db, self.settings, self.adapter)

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)

    def bootstrap(self):
        account = self.accounts.create({"name": "main"})
        self.accounts.import_cookie(account["id"], "cookie-value")
        checked = asyncio.run(self.accounts.check(account["id"]))
        self.assertEqual(checked["status"], "active")

        tpl = self.products.create_template({"account_id": account["id"], "name": "tpl", "title": "VIP", "price": 9.9})
        product = asyncio.run(self.products.publish({"account_id": account["id"], "template_id": tpl["id"]}))
        sku = self.products.create_sku({"product_id": product["id"], "name": "month", "remote_sku_id": "sku-month", "stock": 2})
        kind = self.cards.create_kind({"name": "cards"})
        imported = self.cards.import_cards({"kind_id": kind["id"], "cards": ["A-111", "B-222", "A-111"]})
        self.assertEqual(imported["imported"], 2)
        self.assertEqual(imported["skipped"], 1)
        self.products.bind_card_kind(sku["id"], kind["id"])
        delivery_tpl = self.delivery.create_template({"name": "delivery", "content": "Hi {buyer_name}, card={card_1}, order={order_id}"})
        rule = self.delivery.create_rule({
            "name": "rule",
            "account_id": account["id"],
            "product_id": product["id"],
            "sku_id": sku["id"],
            "delivery_type": "local_card",
            "card_kind_id": kind["id"],
            "card_count": 1,
            "template_id": delivery_tpl["id"],
        })
        return account, product, sku, kind, rule

    def test_delivery_idempotency(self):
        account, product, sku, kind, rule = self.bootstrap()
        order = self.orders.upsert_order({
            "account_id": account["id"],
            "remote_order_id": "O-1",
            "product_id": product["id"],
            "sku_id": sku["id"],
            "buyer_id": "buyer-1",
            "buyer_name": "Alice",
            "title": product["title"],
            "amount": 9.9,
            "status": "paid",
        })
        task = self.delivery.ensure_task_for_order(order["id"])
        task = self.delivery.process_task(task["id"])
        self.assertEqual(task["status"], "delivered")
        stock = self.cards.stock(kind["id"])
        self.assertEqual(stock["delivered"], 1)
        self.assertEqual(stock["unused"], 1)

        task_again = self.delivery.ensure_task_for_order(order["id"])
        task_again = self.delivery.process_task(task_again["id"])
        self.assertEqual(task_again["status"], "delivered")
        stock_again = self.cards.stock(kind["id"])
        self.assertEqual(stock_again["delivered"], 1)
        self.assertEqual(stock_again["unused"], 1)

    def test_stock_empty_manual_required(self):
        account, product, sku, kind, rule = self.bootstrap()
        statuses = []
        for idx in range(3):
            order = self.orders.upsert_order({
                "account_id": account["id"],
                "remote_order_id": "O-%s" % idx,
                "product_id": product["id"],
                "sku_id": sku["id"],
                "buyer_id": "buyer-%s" % idx,
                "buyer_name": "Buyer %s" % idx,
                "title": product["title"],
                "amount": 9.9,
                "status": "paid",
            })
            task = self.delivery.ensure_task_for_order(order["id"])
            task = self.delivery.process_task(task["id"])
            statuses.append(task["status"])
        self.assertIn("manual_required", statuses)

    def test_reply_and_open_take(self):
        account, product, sku, kind, rule = self.bootstrap()
        self.replies.save_default("default answer")
        self.replies.create_rule({"name": "price", "keywords": ["price"], "reply_content": "fixed price", "priority": 1})
        self.assertEqual(self.replies.test({"text": "price?"})["reply"], "fixed price")
        self.assertEqual(self.replies.test({"text": "unknown"})["reply"], "default answer")
        taken = self.cards.open_take({"kind_id": kind["id"], "count": 1, "ref": "open-1"})
        self.assertEqual(taken["cards"], ["A-111"])

    def test_stats_settings_jobs_and_webhook_event(self):
        account, product, sku, kind, rule = self.bootstrap()
        dashboard = self.stats.dashboard()
        self.assertEqual(dashboard["accounts"]["active"], 1)
        low_stock = self.stats.low_stock()
        self.assertEqual(low_stock[0]["id"], kind["id"])
        settings = self.system.save_settings({"notify.low_stock": True, "delivery.default_delay": 3})
        self.assertTrue(settings["notify.low_stock"]["value"])
        job = self.system.create_job({"name": "sync orders", "job_type": "order_sync", "account_id": account["id"], "interval_seconds": 60})
        self.assertEqual(job["enabled"], 1)
        disabled = self.system.set_job_enabled(job["id"], False)
        self.assertEqual(disabled["enabled"], 0)
        webhook = self.open.create_webhook({"name": "local", "url": "https://example.com/hook", "events": ["delivery.success"]})
        emitted = self.open.emit_event("delivery.success", {"order_id": "O-1"})
        self.assertEqual(emitted["matched"][0]["webhook_id"], webhook["id"])

    def test_webhook_hmac_signature(self):
        dispatcher = WebhookDispatcher()
        webhook = {"secret": "top-secret"}
        payload = {"order_id": "O-1"}
        headers, body = dispatcher.build_headers(webhook, "delivery.success", payload, timestamp="1700000000")
        self.assertEqual(body, canonical_json({"event": "delivery.success", "payload": payload}))
        self.assertEqual(headers["X-Xianyu-Signature"], "sha256=" + sign_webhook("top-secret", "1700000000", body))

    def test_scheduler_runs_order_sync_job(self):
        class OrderAdapter(LocalXianyuAdapter):
            async def sync_orders(self, account):
                return [{"remote_order_id": "JOB-1", "buyer_name": "Job Buyer", "status": "paid"}]

        account = self.accounts.create({"name": "main"})
        self.accounts.import_cookie(account["id"], "cookie-value")
        self.delivery.create_rule({"name": "fixed", "account_id": account["id"], "delivery_type": "fixed_text", "fixed_content": "done {order_id}"})
        job = self.system.create_job({"name": "sync", "job_type": "order_sync", "account_id": account["id"], "interval_seconds": 60})
        scheduler = BackgroundScheduler(self.db, self.settings, OrderAdapter())
        result = asyncio.run(scheduler.run_job(job["id"]))
        self.assertTrue(result["result"]["ok"])
        orders = self.orders.list(account_id=account["id"])
        self.assertEqual(orders[0]["remote_order_id"], "JOB-1")
        self.assertEqual(orders[0]["delivery_status"], "delivered")

    def test_remote_product_sync_upserts_products(self):
        class ProductAdapter(LocalXianyuAdapter):
            async def sync_products(self, account):
                return [{"remote_item_id": "P-remote", "title": "Remote Product", "price": 12.3, "status": "on_sale"}]

        account = self.accounts.create({"name": "main"})
        products = ProductService(self.db, self.settings, ProductAdapter())
        result = asyncio.run(products.sync_remote(account["id"]))
        self.assertEqual(result["products"][0]["remote_item_id"], "P-remote")
        self.assertEqual(result["products"][0]["title"], "Remote Product")
        again = asyncio.run(products.sync_remote(account["id"]))
        self.assertEqual(len(self.db.fetchall("SELECT * FROM products WHERE remote_item_id='P-remote'")), 1)
        self.assertEqual(again["products"][0]["price"], 12.3)

    def test_one_time_link_delivery_and_view_limit(self):
        account, product, sku, kind, rule = self.bootstrap()
        self.delivery.create_rule({
            "name": "link-rule",
            "account_id": account["id"],
            "product_id": product["id"],
            "sku_id": sku["id"],
            "delivery_type": "one_time_link",
            "card_kind_id": kind["id"],
            "card_count": 1,
            "fixed_content": "open {delivery_link}",
            "link_max_views": 1,
        })
        self.db.execute("UPDATE delivery_rules SET enabled=0 WHERE id=?", [rule["id"]])
        order = self.orders.upsert_order({"account_id": account["id"], "remote_order_id": "LINK-1", "product_id": product["id"], "sku_id": sku["id"], "status": "paid"})
        task = self.delivery.process_task(self.delivery.ensure_task_for_order(order["id"])["id"])
        self.assertEqual(task["status"], "delivered")
        msg = self.db.fetchone("SELECT * FROM messages WHERE raw_payload_json LIKE '%delivery%' ORDER BY id DESC")
        token = msg["content"].split("/api/v1/delivery/links/")[1]
        first = self.delivery.read_link(token)
        self.assertEqual(first["content"], "A-111")
        with self.assertRaises(Exception):
            self.delivery.read_link(token)

    def test_external_api_delivery_uses_payload_without_httpx(self):
        import app.services as services_module

        class FakeResponse:
            status_code = 200
            text = '{"card":"EXT-CARD"}'

            def json(self):
                return {"card": "EXT-CARD"}

        class FakeClient:
            def __init__(self, timeout=10.0):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, json):
                self.last = {"url": url, "json": json}
                return FakeResponse()

        class FakeHttpx:
            Client = FakeClient

        original_httpx = services_module.httpx
        services_module.httpx = FakeHttpx
        self.addCleanup(lambda: setattr(services_module, "httpx", original_httpx))
        account = self.accounts.create({"name": "main"})
        self.accounts.import_cookie(account["id"], "cookie-value")
        rule = self.delivery.create_rule({"name": "external", "account_id": account["id"], "delivery_type": "external_api", "external_api_url": "https://example.com/deliver", "external_api_payload": {"channel": "test"}, "fixed_content": "result {external_result}"})
        order = self.orders.upsert_order({"account_id": account["id"], "remote_order_id": "EXT-1", "status": "paid"})
        task = self.delivery.process_task(self.delivery.ensure_task_for_order(order["id"])["id"])
        self.assertEqual(task["status"], "delivered")
        msg = self.db.fetchone("SELECT * FROM messages ORDER BY id DESC")
        self.assertIn("EXT-CARD", msg["content"])

    def test_auto_reply_sends_message_on_receive(self):
        account = self.accounts.create({"name": "main"})
        self.accounts.import_cookie(account["id"], "cookie-value")
        self.replies.create_rule({"name": "hello", "keywords": ["hello"], "reply_content": "world", "priority": 1})
        incoming = asyncio.run(self.chats.receive_text({"account_id": account["id"], "remote_session_id": "S-1", "buyer_id": "B-1", "content": "hello"}))
        self.assertIn("auto_reply", incoming)
        messages = self.chats.messages(incoming["session_id"])
        self.assertEqual([m["direction"] for m in messages], ["in", "out"])
        self.assertEqual(messages[1]["content"], "world")

    def test_open_api_key_signature_and_warehouse_records(self):
        api_key = self.open.create_api_key({"name": "local", "key_id": "key-1", "secret": "secret-1", "scopes": ["open"], "ip_whitelist": ["127.0.0.1"]})
        body = '{"kind_id":1}'
        timestamp = str(int(__import__("time").time()))
        signature = "sha256=" + sign_payload("secret-1", timestamp, body)
        verified = self.open.verify_api_request(api_key["key_id"], timestamp, body, signature, ip="127.0.0.1", scope="open")
        self.assertTrue(verified["ok"])
        source = self.warehouse.create_source({"name": "supplier", "contact": "ops", "metadata": {"level": 1}})
        kind = self.cards.create_kind({"name": "warehouse cards"})
        record = self.warehouse.create_record({"source_id": source["id"], "kind_id": kind["id"], "record_type": "purchase", "quantity": 10, "amount": 99.5, "payload": {"po": "P-1"}})
        self.assertEqual(record["quantity"], 10)
        self.assertEqual(self.warehouse.list_records(kind_id=kind["id"])[0]["payload"]["po"], "P-1")

    def test_merchant_auto_delivery_product_workflow(self):
        account = self.merchant.ensure_account({"name": "store", "cookie": "cookie-value"})
        created = asyncio.run(self.merchant.create_auto_delivery_product({
            "account_id": account["id"],
            "title": "视频会员月卡",
            "price": 19.9,
            "sku_name": "月卡",
            "cards": ["CARD-A", "CARD-B"],
            "delivery_message": "订单 {order_id} 卡密：{card_1}",
        }))
        self.assertEqual(created["card_import"]["imported"], 2)
        result = self.merchant.test_paid_order({
            "account_id": account["id"],
            "product_id": created["product"]["id"],
            "sku_id": created["sku"]["id"],
            "remote_order_id": "MERCHANT-1",
        })
        self.assertEqual(result["delivery_task"]["status"], "delivered")
        self.assertIn("CARD-A", result["messages"][-1]["content"])
        pending = self.merchant.pending_work()
        self.assertEqual(pending["manual_delivery_tasks"], [])

    def test_merchant_defaults_and_inventory_import(self):
        defaults = self.merchant.setup_defaults({
            "default_reply": "您好，正在为您处理",
            "reply_rules": [{"name": "库存", "keywords": ["有货"], "reply_content": "有货，可以下单"}],
            "create_jobs": True,
        })
        self.assertEqual(len(defaults["reply_rules"]), 1)
        self.assertGreaterEqual(len(defaults["jobs"]), 3)
        imported = self.merchant.import_inventory({
            "card_kind_name": "补货卡密",
            "source_name": "供应商A",
            "cards": ["X-1", "X-2", "X-1"],
            "amount": 10,
        })
        self.assertEqual(imported["import"]["imported"], 2)
        self.assertEqual(imported["stock"]["unused"], 2)


if __name__ == "__main__":
    unittest.main()
