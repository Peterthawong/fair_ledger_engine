from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GamingSettings(BaseSettings):
    """Env prefix ``FLE_GAMING_``. Defaults are deliberately strict (fail closed)."""

    model_config = SettingsConfigDict(env_prefix="FLE_GAMING_", env_file=".env", extra="ignore")

    house_edge_bp: int = Field(100, ge=0, lt=10_000)  # 1.00%
    min_stake: int = Field(1, ge=1)
    max_stake: int = 10_000_000

    # --- compliance -------------------------------------------------------------------
    require_kyc: bool = True
    # Header set by a trusted edge (Cloudflare: CF-IPCountry). Never trust a client-set header
    # unless the edge strips/overwrites it.
    country_header: str = "CF-IPCountry"
    allow_unknown_country: bool = False
    # If non-empty, only these countries may play (licence footprint). Always applied in addition
    # to blocked_countries.
    allowed_countries: list[str] = Field(default_factory=list)
    # Thailand is blocked by default: real-money online gambling is not licensed there.
    blocked_countries: list[str] = Field(default_factory=lambda: ["TH"])
    limit_window_hours: int = 24
