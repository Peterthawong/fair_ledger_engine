from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .state_machine import BetState, RoundState


def _now() -> datetime:
    return datetime.now(UTC)


def _pg_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    return SAEnum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])


class AccountKind(str, enum.Enum):
    USER = "user"  # player wallet, must never go negative
    HOUSE = "house"  # operator bankroll
    ESCROW = "escrow"  # stakes + reserved winnings of open bets
    EXTERNAL = "external"  # the outside world (cash-in / cash-out); may go negative


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[AccountKind] = mapped_column(_pg_enum(AccountKind, "account_kind"))
    currency: Mapped[str] = mapped_column(String(8))
    balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    allow_negative: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("owner_id", "kind", "currency", name="uq_account_owner_kind_currency"),
        # Last line of defence: even a buggy code path cannot overdraw a wallet.
        CheckConstraint("allow_negative OR balance >= 0", name="ck_account_non_negative"),
    )


class JournalTransaction(Base):
    """One balanced journal transaction. ``idempotency_key`` makes every posting exactly-once."""

    __tablename__ = "ledger_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    reference: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())


class Entry(Base):
    """Immutable ledger line. Sum of ``amount`` per transaction is always 0."""

    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    amount: Mapped[int] = mapped_column(BigInteger)
    balance_after: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())

    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_entry_nonzero"),
        Index("ix_entries_account_id_id", "account_id", "id"),
    )


class OutboxEvent(Base):
    """Transactional outbox: written in the same DB transaction as the state change it describes."""

    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_outbox_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )


class Round(Base):
    __tablename__ = "rounds"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    game: Mapped[str] = mapped_column(String(16), default="dice")
    currency: Mapped[str] = mapped_column(String(8))
    state: Mapped[RoundState] = mapped_column(_pg_enum(RoundState, "round_state"), default=RoundState.OPEN)
    # Secret until the round is settled/cancelled. Never serialise this field before reveal.
    server_seed: Mapped[str] = mapped_column(String(64))
    server_seed_hash: Mapped[str] = mapped_column(String(64))
    client_seed: Mapped[str | None] = mapped_column(String(64))
    nonce: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_revealed(self) -> bool:
        return self.state in (RoundState.SETTLED, RoundState.CANCELLED)


class Bet(Base):
    __tablename__ = "bets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rounds.id"))
    user_id: Mapped[str] = mapped_column(String(64))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    stake: Mapped[int] = mapped_column(BigInteger)
    target: Mapped[int] = mapped_column(Integer)
    multiplier_bp: Mapped[int] = mapped_column(Integer)
    potential_payout: Mapped[int] = mapped_column(BigInteger)
    payout: Mapped[int | None] = mapped_column(BigInteger)
    client_seed: Mapped[str] = mapped_column(String(64))
    state: Mapped[BetState] = mapped_column(_pg_enum(BetState, "bet_state"), default=BetState.PLACED)
    placed_tx_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), unique=True)
    settle_tx_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_transactions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now())

    __table_args__ = (
        CheckConstraint("stake > 0", name="ck_bet_stake_positive"),
        CheckConstraint("potential_payout >= stake", name="ck_bet_payout_ge_stake"),
        Index("ix_bets_round_id_id", "round_id", "id"),
        Index("ix_bets_user_id", "user_id"),
    )
