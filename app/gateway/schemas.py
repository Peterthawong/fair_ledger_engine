from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.engine import rng
from app.ledger.models import Account, Bet, Entry, Round

Currency = Field(default=None, min_length=3, max_length=8, pattern=r"^[A-Z]{3,8}$")


class AccountCreate(BaseModel):
    currency: str | None = Currency


class AccountOut(BaseModel):
    id: uuid.UUID
    owner_id: str
    kind: str
    currency: str
    balance: int

    @classmethod
    def of(cls, a: Account) -> "AccountOut":
        return cls(id=a.id, owner_id=a.owner_id, kind=a.kind.value, currency=a.currency, balance=a.balance)


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    transaction_id: uuid.UUID
    amount: int
    balance_after: int
    created_at: datetime


class AmountIn(BaseModel):
    amount: int = Field(gt=0, le=10**15)
    currency: str | None = Currency
    reference: str | None = Field(default=None, max_length=128)


class DepositIn(AmountIn):
    user_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,64}$")


class TransferIn(AmountIn):
    to_user_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,64}$")


class TransactionOut(BaseModel):
    transaction_id: uuid.UUID
    kind: str
    created: bool
    balance: int | None = None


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
            state=r.state.value,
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
            state=b.state.value,
        )


class ReconciliationOut(BaseModel):
    currency: str
    ok: bool
    trial_balance: int
    mismatched_accounts: list[str]
    unbalanced_transactions: list[str]


VerifyOut = dict[str, Any]
