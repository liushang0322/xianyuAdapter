import hashlib
import hmac
import json
import time
from typing import Callable, Dict, Optional

try:
    import httpx
except ModuleNotFoundError:  # pragma: no cover - optional dependency for local stdlib tests.
    httpx = None


def canonical_json(payload):
    return json.dumps(payload if payload is not None else {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sign_webhook(secret: str, timestamp: str, body: str) -> str:
    message = "%s.%s" % (timestamp, body)
    return hmac.new((secret or "").encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


class WebhookDispatcher:
    def __init__(self, timeout_seconds: float = 5.0, sender: Optional[Callable[[str, Dict, str], Dict]] = None):
        self.timeout_seconds = timeout_seconds
        self.sender = sender

    def build_headers(self, webhook, event, payload, timestamp=None):
        timestamp = timestamp or str(int(time.time()))
        body = canonical_json({"event": event, "payload": payload})
        headers = {
            "Content-Type": "application/json",
            "X-Xianyu-Event": event,
            "X-Xianyu-Timestamp": timestamp,
        }
        if webhook.get("secret"):
            headers["X-Xianyu-Signature"] = "sha256=" + sign_webhook(webhook.get("secret"), timestamp, body)
        return headers, body

    def dispatch(self, webhook, event, payload):
        headers, body = self.build_headers(webhook, event, payload)
        if self.sender:
            return self.sender(webhook["url"], headers, body)
        if httpx is None:
            return {"status": "failed", "error": "httpx is required for webhook dispatch"}
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(webhook["url"], headers=headers, content=body)
            return {"status": "delivered" if response.status_code < 400 else "failed", "status_code": response.status_code, "body": response.text[:1000]}
        except Exception as exc:  # pragma: no cover - network failures vary by environment.
            return {"status": "failed", "error": str(exc)}
