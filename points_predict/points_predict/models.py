from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ledger_core.ledger.db import Base
from ledger_core.ledger.models import pg_enum, utcnow
from ledger_core.ledger.state_machine import StateMachine
from ledger_core.ledger.tenancy import TenantScoped


class MarketState(enum.StrEnum):
    OPEN = "open"  # accepting predictions
    CLOSED = "closed"  # event started; waiting for the real-world result
    RESOLVED = "resolved"  # pool paid out to winners
    VOID = "void"  # cancelled; every stake refunded


class PredictionState(enum.StrEnum):
    PLACED = "placed"
    WON = "won"
    LOST = "lost"
    REFUNDED = "refunded"


MARKET_SM: StateMachine[MarketState] = StateMachine(
    {
        MarketState.OPEN: {MarketState.CLOSED, MarketState.VOID},
        MarketState.CLOSED: {MarketState.RESOLVED, MarketState.VOID},
        MarketState.RESOLVED: set(),
        MarketState.VOID: set(),
    }
)

PREDICTION_SM: StateMachine[PredictionState] = StateMachine(
    {
        PredictionState.PLACED: {PredictionState.WON, PredictionState.LOST, PredictionState.REFUNDED},
        PredictionState.WON: set(),
        PredictionState.LOST: set(),
        PredictionState.REFUNDED: set(),
    }
)


class Market(TenantScoped, Base):
    __tablename__ = "points_markets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    outcomes: Mapped[list[str]] = mapped_column(JSONB)
    currency: Mapped[str] = mapped_column(String(8))
    state: Mapped[MarketState] = mapped_column(pg_enum(MarketState, "points_market_state"), default=MarketState.OPEN)
    rake_bp: Mapped[int] = mapped_column(Integer, default=0)
    resolved_outcome: Mapped[int | None] = mapped_column(Integer)
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("rake_bp >= 0 AND rake_bp < 10000", name="ck_market_rake"),)

    @property
    def escrow_owner(self) -> str:
        return f"market:{self.id}"


class Prediction(TenantScoped, Base):
    __tablename__ = "points_predictions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    market_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("points_markets.id"))
    user_id: Mapped[str] = mapped_column(String(64))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    outcome: Mapped[int] = mapped_column(Integer)
    stake: Mapped[int] = mapped_column(BigInteger)
    payout: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[PredictionState] = mapped_column(
        pg_enum(PredictionState, "points_prediction_state"), default=PredictionState.PLACED
    )
    placed_tx_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), unique=True)
    settle_tx_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_transactions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("stake > 0", name="ck_prediction_stake_positive"),
        Index("ix_points_predictions_market", "market_id", "id"),
        Index("ix_points_predictions_user", "user_id"),
    )
