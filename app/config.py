from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_TOKEN_SECRET = "dev-token-secret-change-me"
_DEV_ADMIN_KEY = "dev-admin-key-change-me"


class Settings(BaseSettings):
    """All settings are read from env vars prefixed with ``FLE_`` (e.g. ``FLE_DATABASE_URL``)."""

    model_config = SettingsConfigDict(env_prefix="FLE_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/fair_ledger"
    db_pool_size: int = 20
    db_max_overflow: int = 20
    auto_create_schema: bool = True

    # Empty -> in-process event bus (single instance / dev only)
    redis_url: str | None = "redis://localhost:6379/0"
    redis_channel_prefix: str = "fle:"

    token_secret: str = _DEV_TOKEN_SECRET
    admin_api_key: str = _DEV_ADMIN_KEY

    # Amounts are integer minor units (e.g. satang / cents)
    default_currency: str = "THB"
    house_edge_bp: int = 100  # 1.00%
    min_stake: int = 1
    max_stake: int = 10_000_000

    outbox_batch_size: int = 100
    outbox_poll_interval: float = 0.2
    outbox_max_attempts: int = 20

    stream_queue_size: int = 256
    sse_heartbeat_seconds: float = 15.0

    @model_validator(mode="after")
    def _check_secrets(self) -> "Settings":
        if self.env == "production" and (
            self.token_secret == _DEV_TOKEN_SECRET or self.admin_api_key == _DEV_ADMIN_KEY
        ):
            raise ValueError("FLE_TOKEN_SECRET and FLE_ADMIN_API_KEY must be set in production")
        if not 0 <= self.house_edge_bp < 10_000:
            raise ValueError("house_edge_bp must be in [0, 10000)")
        if self.min_stake < 1 or self.max_stake < self.min_stake:
            raise ValueError("invalid stake limits")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
