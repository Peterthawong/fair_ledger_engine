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
from .tenancy import TenantScoped


def utcnow() -> datetime:
    return datetime.now(UTC)


def pg_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    return SAEnum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])


class AccountKind(enum.StrEnum):
    """Core account kinds. The column is a plain string so modules can add their own kinds."""

    USER = "user"  # end-user wallet, must never go negative
    OPERATOR = "operator"  # business bankroll / revenue
    ESCROW = "escrow"  # funds held for open obligations (bets, orders, pools)
    EXTERNAL = "external"  # the outside world (cash-in / cash-out, point issuance); may go negative


class Account(TenantScoped, Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(8))
    balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    allow_negative: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "kind", "currency", name="uq_account_owner_kind_currency"),
        # Last line of defence: even a buggy code path cannot overdraw a wallet.
        CheckConstraint("allow_negative OR balance >= 0", name="ck_account_non_negative"),
    )


class JournalTransaction(TenantScoped, Base):
    """One balanced journal transaction. ``idempotency_key`` makes every posting exactly-once."""

    __tablename__ = "ledger_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    reference: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_tx_tenant_idempotency_key"),)


class Entry(TenantScoped, Base):
    """Immutable ledger line. Sum of ``amount`` per transaction is always 0."""

    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    amount: Mapped[int] = mapped_column(BigInteger)
    balance_after: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_entry_nonzero"),
        Index("ix_entries_account_id_id", "account_id", "id"),
    )


class OutboxEvent(TenantScoped, Base):
    """Transactional outbox: written in the same DB transaction as the state change it describes."""

    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_outbox_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )


class Tenant(Base):
    """A client of the platform (not tenant-scoped itself).

    ``admin_key_hash`` is SHA-256 of the tenant's admin API key; the key is shown once on creation.
    ``token_secret`` signs the tenant's user tokens and must be readable by the server, so protect
    this table (encrypt the column with KMS in production).
    """

    __tablename__ = "tenants"

    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    admin_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_secret: Mapped[str] = mapped_column(String(128))
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
