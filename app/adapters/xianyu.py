import time

try:
    import httpx
except ModuleNotFoundError:  # pragma: no cover - optional dependency for local stdlib tests.
    httpx = None

from app.core.errors import AppError


class XianyuAdapter:
    async def check_login(self, account):
        raise NotImplementedError

    async def send_text(self, account, session, text):
        raise NotImplementedError

    async def send_image(self, account, session, image_path):
        raise NotImplementedError

    async def publish_product(self, account, payload):
        raise NotImplementedError

    async def down_product(self, account, remote_item_id):
        raise NotImplementedError

    async def restore_product(self, account, remote_item_id):
        raise NotImplementedError

    async def sync_orders(self, account):
        raise NotImplementedError

    async def sync_products(self, account):
        raise NotImplementedError

    async def poll_messages(self, account):
        return []


class LocalXianyuAdapter(XianyuAdapter):
    async def check_login(self, account):
        return {
            "valid": bool(account.get("cookie_encrypted") or account.get("profile_path")),
            "nickname": account.get("nickname") or account.get("name"),
            "xianyu_user_id": account.get("xianyu_user_id") or "local_%s" % account.get("id"),
        }

    async def send_text(self, account, session, text):
        return {"ok": True, "remote_message_id": "local_msg_%d" % int(time.time() * 1000)}

    async def send_image(self, account, session, image_path):
        return {"ok": True, "remote_message_id": "local_img_%d" % int(time.time() * 1000)}

    async def publish_product(self, account, payload):
        return {"ok": True, "remote_item_id": "local_item_%d" % int(time.time() * 1000), "status": "on_sale"}

    async def down_product(self, account, remote_item_id):
        return {"ok": True, "status": "down"}

    async def restore_product(self, account, remote_item_id):
        return {"ok": True, "status": "on_sale"}

    async def sync_orders(self, account):
        return []

    async def sync_products(self, account):
        return []

    async def poll_messages(self, account):
        return []


class HttpXianyuAdapter(XianyuAdapter):
    def __init__(self, base_url, token="", timeout=10.0):
        if not base_url:
            raise AppError("ADAPTER_CONFIG_REQUIRED", "XIANYU_API_BASE_URL is required for http adapter")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer %s" % self.token
        return headers

    async def _request(self, method, path, payload=None):
        if httpx is None:
            raise AppError("HTTPX_REQUIRED", "httpx is required for http/playwright adapter", status_code=500)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.request(method, self.base_url + path, json=payload, headers=self._headers())
        if response.status_code >= 400:
            raise AppError("XIANYU_HTTP_ERROR", "xianyu http adapter request failed: %s" % response.text[:200], status_code=502)
        data = response.json() if response.content else {}
        if isinstance(data, dict) and "data" in data and "success" in data:
            if not data.get("success"):
                raise AppError("XIANYU_HTTP_ERROR", data.get("error") or "xianyu http adapter request failed", status_code=502)
            return data.get("data") or {}
        return data

    async def check_login(self, account):
        return await self._request("POST", "/check-login", {"account": account})

    async def send_text(self, account, session, text):
        return await self._request("POST", "/messages/text", {"account": account, "session": session, "text": text})

    async def send_image(self, account, session, image_path):
        return await self._request("POST", "/messages/image", {"account": account, "session": session, "image_path": image_path})

    async def publish_product(self, account, payload):
        return await self._request("POST", "/products", {"account": account, "product": payload})

    async def down_product(self, account, remote_item_id):
        return await self._request("POST", "/products/%s/down" % remote_item_id, {"account": account})

    async def restore_product(self, account, remote_item_id):
        return await self._request("POST", "/products/%s/restore" % remote_item_id, {"account": account})

    async def sync_orders(self, account):
        result = await self._request("POST", "/orders/sync", {"account": account})
        return result.get("orders", result if isinstance(result, list) else [])

    async def sync_products(self, account):
        result = await self._request("POST", "/products/sync", {"account": account})
        return result.get("products", result if isinstance(result, list) else [])

    async def poll_messages(self, account):
        result = await self._request("POST", "/messages/poll", {"account": account})
        return result.get("messages", result if isinstance(result, list) else [])


class PlaywrightXianyuAdapter(HttpXianyuAdapter):
    """Production adapter seam for a browser automation sidecar.

    The backend talks to a Playwright sidecar over HTTP so browser/session details
    stay outside business services. Set XIANYU_AUTO_ADAPTER=playwright and
    XIANYU_API_BASE_URL to the sidecar URL.
    """

    pass


def create_xianyu_adapter(settings):
    mode = (settings.adapter_mode or "local").lower()
    if mode == "local":
        return LocalXianyuAdapter()
    if mode == "http":
        return HttpXianyuAdapter(settings.xianyu_api_base_url, settings.xianyu_api_token)
    if mode == "playwright":
        return PlaywrightXianyuAdapter(settings.xianyu_api_base_url, settings.xianyu_api_token)
    raise AppError("ADAPTER_MODE_UNSUPPORTED", "unsupported adapter mode: %s" % settings.adapter_mode)
