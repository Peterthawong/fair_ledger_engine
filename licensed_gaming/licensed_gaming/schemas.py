from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from ledger_core.gateway.schemas import Currency

from . import rng
from .models import Bet, KycStatus, PlayerProfile, Round


class RoundOpenIn(BaseModel):
    currency: str | None = Currency
    game: str = "dice"


class RoundOut(BaseModel):
    id: uuid.UUID
    game: str
    currency: str
    state: str
    server_seed_hash: str
    server_seed: str | None  # only after settle/cancel
    client_seed: str | None
    nonce: int
    result: int | None
    created_at: datetime
    locked_at: datetime | None
    settled_at: datetime | None

    @classmethod
    def of(cls, r: Round) -> "RoundOut":
        return cls(
            id=r.id,
            game=r.game,
            currency=r.currency,
            state=str(r.state),
            server_seed_hash=r.server_seed_hash,
            server_seed=r.server_seed if r.is_revealed else None,
            client_seed=r.client_seed,
            nonce=r.nonce,
            result=r.result,
            created_at=r.created_at,
            locked_at=r.locked_at,
            settled_at=r.settled_at,
        )


class BetIn(BaseModel):
    stake: int = Field(gt=0)
    target: int = Field(description="win if roll (0..9999) < target")
    client_seed: str = Field(default_factory=rng.new_client_seed, pattern=r"^[A-Za-z0-9_\-]{1,64}$")


class BetOut(BaseModel):
    id: uuid.UUID
    round_id: uuid.UUID
    stake: int
    target: int
    multiplier_bp: int
    potential_payout: int
    payout: int | None
    client_seed: str
    state: str

    @classmethod
    def of(cls, b: Bet) -> "BetOut":
        return cls(
            id=b.id,
            round_id=b.round_id,
            stake=b.stake,
            target=b.target,
            multiplier_bp=b.multiplier_bp,
            potential_payout=b.potential_payout,
            payout=b.payout,
            client_seed=b.client_seed,
            state=str(b.state),
        )


class ProfileOut(BaseModel):
    user_id: str
    kyc_status: str
    country: str | None
    self_excluded_until: datetime | None
    max_stake: int | None
    daily_loss_limit: int | None
    daily_deposit_limit: int | None

    @classmethod
    def of(cls, p: PlayerProfile) -> "ProfileOut":
        return cls(
            user_id=p.user_id,
            kyc_status=str(p.kyc_status),
            country=p.country,
            self_excluded_until=p.self_excluded_until,
            max_stake=p.max_stake,
            daily_loss_limit=p.daily_loss_limit,
            daily_deposit_limit=p.daily_deposit_limit,
        )


class LimitsIn(BaseModel):
    max_stake: int | None = Field(default=None, gt=0)
    daily_loss_limit: int | None = Field(default=None, gt=0)
    daily_deposit_limit: int | None = Field(default=None, gt=0)


class SelfExcludeIn(BaseModel):
    days: int = Field(ge=1, le=3650)


class AdminProfileIn(BaseModel):
    kyc_status: KycStatus | None = None
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    max_stake: int | None = Field(default=None, gt=0)
    daily_loss_limit: int | None = Field(default=None, gt=0)
    daily_deposit_limit: int | None = Field(default=None, gt=0)
