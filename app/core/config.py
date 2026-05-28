import os
from dataclasses import dataclass


@dataclass
class Settings:
    db_path: str = "data/xianyu_auto.db"
    secret_key: str = "change-me-local-secret"
    adapter_mode: str = "local"
    xianyu_api_base_url: str = ""
    xianyu_api_token: str = ""
    scheduler_enabled: bool = False
    scheduler_tick_seconds: int = 30
    webhook_dispatch_enabled: bool = False
    webhook_timeout_seconds: float = 5.0
    public_base_url: str = ""

    @classmethod
    def from_env(cls, db_path=None):
        def env_bool(name, default=False):
            value = os.getenv(name)
            if value is None:
                return default
            return value.strip().lower() in ("1", "true", "yes", "on")

        return cls(
            db_path=db_path or os.getenv("XIANYU_AUTO_DB", "data/xianyu_auto.db"),
            secret_key=os.getenv("XIANYU_AUTO_SECRET", "change-me-local-secret"),
            adapter_mode=os.getenv("XIANYU_AUTO_ADAPTER", "local"),
            xianyu_api_base_url=os.getenv("XIANYU_API_BASE_URL", ""),
            xianyu_api_token=os.getenv("XIANYU_API_TOKEN", ""),
            scheduler_enabled=env_bool("XIANYU_SCHEDULER_ENABLED", False),
            scheduler_tick_seconds=int(os.getenv("XIANYU_SCHEDULER_TICK_SECONDS", "30")),
            webhook_dispatch_enabled=env_bool("XIANYU_WEBHOOK_DISPATCH_ENABLED", False),
            webhook_timeout_seconds=float(os.getenv("XIANYU_WEBHOOK_TIMEOUT_SECONDS", "5")),
            public_base_url=os.getenv("XIANYU_PUBLIC_BASE_URL", ""),
        )
