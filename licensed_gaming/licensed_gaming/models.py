from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from ledger_core.ledger.db import Base
from ledger_core.ledger.models import pg_enum, utcnow
from ledger_core.ledger.state_machine import StateMachine
from ledger_core.ledger.tenancy import TenantScoped, tenant_for_insert


class RoundState(enum.StrEnum):
    OPEN = "open"  # commitment published, accepting bets
    LOCKED = "locked"  # no more bets, client seed fixed
    SETTLED = "settled"  # server seed revealed, bets paid out
    CANCELLED = "cancelled"  # all bets refunded


class BetState(enum.StrEnum):
    PLACED = "placed"
    WON = "won"
    LOST = "lost"
    REFUNDED = "refunded"


class KycStatus(enum.StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"


ROUND_SM: StateMachine[RoundState] = StateMachine(
    {
        RoundState.OPEN: {RoundState.LOCKED, RoundState.CANCELLED},
        RoundState.LOCKED: {RoundState.SETTLED, RoundState.CANCELLED},
        RoundState.SETTLED: set(),
        RoundState.CANCELLED: set(),
    }
)

BET_SM: StateMachine[BetState] = StateMachine(
    {
        BetState.PLACED: {BetState.WON, BetState.LOST, BetState.REFUNDED},
        BetState.WON: set(),
        BetState.LOST: set(),
        BetState.REFUNDED: set(),
    }
)


class Round(TenantScoped, Base):
    __tablename__ = "gaming_rounds"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    game: Mapped[str] = mapped_column(String(16), default="dice")
    currency: Mapped[str] = mapped_column(String(8))
    state: Mapped[RoundState] = mapped_column(pg_enum(RoundState, "gaming_round_state"), default=RoundState.OPEN)
    # Secret until the round is settled/cancelled. Never serialise this field before reveal.
    server_seed: Mapped[str] = mapped_column(String(64))
    server_seed_hash: Mapped[str] = mapped_column(String(64))
    client_seed: Mapped[str | None] = mapped_column(String(64))
    nonce: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_revealed(self) -> bool:
        return self.state in (RoundState.SETTLED, RoundState.CANCELLED)


class Bet(TenantScoped, Base):
    __tablename__ = "gaming_bets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gaming_rounds.id"))
    user_id: Mapped[str] = mapped_column(String(64))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    stake: Mapped[int] = mapped_column(BigInteger)
    target: Mapped[int] = mapped_column(Integer)
    multiplier_bp: Mapped[int] = mapped_column(Integer)
    potential_payout: Mapped[int] = mapped_column(BigInteger)
    payout: Mapped[int | None] = mapped_column(BigInteger)
    client_seed: Mapped[str] = mapped_column(String(64))
    state: Mapped[BetState] = mapped_column(pg_enum(BetState, "gaming_bet_state"), default=BetState.PLACED)
    placed_tx_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), unique=True)
    settle_tx_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_transactions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("stake > 0", name="ck_bet_stake_positive"),
        CheckConstraint("potential_payout >= stake", name="ck_bet_payout_ge_stake"),
        Index("ix_gaming_bets_round_id_id", "round_id", "id"),
        Index("ix_gaming_bets_user_created", "user_id", "created_at"),
    )


class PlayerProfile(TenantScoped, Base):
    """Responsible-gaming / compliance state per player. Locked FOR UPDATE on every bet."""

    __tablename__ = "gaming_player_profiles"

    tenant_id: Mapped[str] = mapped_column(String(32), primary_key=True, default=tenant_for_insert)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kyc_status: Mapped[KycStatus] = mapped_column(pg_enum(KycStatus, "gaming_kyc_status"), default=KycStatus.PENDING)
    country: Mapped[str | None] = mapped_column(String(2))  # ISO-3166 alpha-2 from KYC
    self_excluded_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_stake: Mapped[int | None] = mapped_column(BigInteger)
    daily_loss_limit: Mapped[int | None] = mapped_column(BigInteger)
    daily_deposit_limit: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )
