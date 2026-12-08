from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class PointsSettings(BaseSettings):
    """Env prefix ``FLE_POINTS_``."""

    model_config = SettingsConfigDict(env_prefix="FLE_POINTS_", env_file=".env", extra="ignore")

    currency: str = "PTS"
    daily_bonus: int = Field(100, ge=0)  # 0 disables the daily bonus
    min_stake: int = Field(1, ge=1)
    max_stake: int = 100_000
    default_rake_bp: int = Field(0, ge=0, lt=10_000)  # points sink, not revenue
    max_outcomes: int = 20
