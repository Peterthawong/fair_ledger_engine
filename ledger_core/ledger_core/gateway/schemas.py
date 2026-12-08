from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from ledger_core.ledger.models import Account

Currency = Field(default=None, min_length=2, max_length=8, pattern=r"^[A-Z]{2,8}$")
UserId = Field(pattern=r"^[A-Za-z0-9_\-]{1,64}$")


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
        return cls(id=a.id, owner_id=a.owner_id, kind=str(a.kind), currency=a.currency, balance=a.balance)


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
    user_id: str = UserId


class TransferIn(AmountIn):
    to_user_id: str = UserId


class TransactionOut(BaseModel):
    transaction_id: uuid.UUID
    kind: str
    created: bool
    balance: int | None = None


class ReconciliationOut(BaseModel):
    currency: str
    ok: bool
    trial_balance: int
    mismatched_accounts: list[str]
    unbalanced_transactions: list[str]
