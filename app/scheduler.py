import asyncio
from datetime import datetime, timedelta

from app.services import AccountService, ChatService, DeliveryService, OrderService, ProductService, SystemService, dumps


def utcnow_iso():
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


class BackgroundScheduler:
    def __init__(self, db, settings, adapter):
        self.db = db
        self.settings = settings
        self.adapter = adapter
        self._stop = None
        self._task = None

    async def start(self):
        if self._task is None:
            self._stop = asyncio.Event()
            self._stop.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task is not None:
            self._stop.set()
            await self._task
            self._task = None
            self._stop = None

    async def _loop(self):
        while not self._stop.is_set():
            try:
                await self.run_due_jobs()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=max(1, self.settings.scheduler_tick_seconds))
            except asyncio.TimeoutError:
                pass

    async def run_due_jobs(self):
        jobs = self.db.fetchall(
            "SELECT * FROM scheduler_jobs WHERE enabled=1 AND (next_run_at IS NULL OR next_run_at <= CURRENT_TIMESTAMP) ORDER BY id ASC"
        )
        results = []
        for job in jobs:
            results.append(await self.run_job(job["id"]))
        return results

    async def run_job(self, job_id):
        system = SystemService(self.db, self.settings, self.adapter)
        job = system.run_job_started(job_id)
        try:
            if job["job_type"] == "order_sync":
                result = await self._sync_orders(job)
            elif job["job_type"] == "product_sync":
                result = await self._sync_products(job)
            elif job["job_type"] == "message_poll":
                result = await self._poll_messages(job)
            else:
                result = {"ok": False, "error": "unsupported job type"}
            system.run_job_finished(job_id, result)
            return {"job": self.db.fetchone("SELECT * FROM scheduler_jobs WHERE id=?", [job_id]), "result": result}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
            system.run_job_finished(job_id, result)
            return {"job": self.db.fetchone("SELECT * FROM scheduler_jobs WHERE id=?", [job_id]), "result": result}

    async def _sync_orders(self, job):
        accounts = self._job_accounts(job)
        order_service = OrderService(self.db, self.settings, self.adapter)
        delivery_service = DeliveryService(self.db, self.settings, self.adapter)
        synced = []
        for account in accounts:
            remote_orders = await self.adapter.sync_orders(account)
            for item in remote_orders:
                item.setdefault("account_id", account["id"])
                order = order_service.upsert_order(item)
                task = None
                if order["status"] in ("paid", "wait_deliver"):
                    task = delivery_service.ensure_task_for_order(order["id"])
                    if task and task["status"] in ("pending", "retrying"):
                        task = delivery_service.process_task(task["id"])
                synced.append({"order": order, "delivery_task": task})
        return {"ok": True, "orders": synced}

    async def _sync_products(self, job):
        products = []
        product_service = ProductService(self.db, self.settings, self.adapter)
        for account in self._job_accounts(job):
            products.append(await product_service.sync_remote(account["id"]))
        return {"ok": True, "products": products}

    async def _poll_messages(self, job):
        if not hasattr(self.adapter, "poll_messages"):
            return {"ok": True, "messages": []}
        messages = []
        chat_service = ChatService(self.db, self.settings, self.adapter)
        for account in self._job_accounts(job):
            for item in await self.adapter.poll_messages(account):
                item.setdefault("account_id", account["id"])
                messages.append(await chat_service.receive_text(item))
        return {"ok": True, "messages": messages}

    def _job_accounts(self, job):
        if job.get("account_id"):
            return [AccountService(self.db, self.settings, self.adapter).raw(job["account_id"])]
        return self.db.fetchall("SELECT * FROM xianyu_accounts WHERE status='active' ORDER BY id ASC")


def next_run_from_interval(interval_seconds):
    if not interval_seconds:
        return None
    return (datetime.utcnow() + timedelta(seconds=int(interval_seconds))).replace(microsecond=0).isoformat() + "Z"
