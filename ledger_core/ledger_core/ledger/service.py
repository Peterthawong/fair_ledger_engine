"""Double-entry posting with row locking and exactly-once (idempotent) semantics.

Invariants enforced here (and, where possible, again by DB constraints):
  * every transaction has >= 2 postings that sum to exactly 0, in a single currency
  * accounts are locked with ``SELECT ... FOR UPDATE`` in ascending id order -> no deadlocks
    between concurrent postings
  * non-``allow_negative`` accounts never go below 0
  * the same idempotency key always maps to the same transaction; reusing it with a different
    request raises :class:`IdempotencyConflict`
  * an outbox event is written in the same DB transaction as the money movement
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import (
    CurrencyMismatch,
    IdempotencyConflict,
    InsufficientFunds,
    NotFound,
    UnbalancedTransaction,
)
from .models import Account, AccountKind, Entry, JournalTransaction, OutboxEvent
from .tenancy import current_tenant

SYSTEM_OWNER = "system"


@dataclass(frozen=True)
class Posting:
    account_id: uuid.UUID
    amount: int  # signed minor units: + credit to the account balance, - debit


@dataclass(frozen=True)
class OutboxMessage:
    topic: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PostResult:
    transaction: JournalTransaction
    created: bool  # False -> idempotent replay, nothing was written


def fingerprint(*parts: Any) -> str:
    blob = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def postings_fingerprint(kind: str, postings: Sequence[Posting], reference: str | None) -> str:
    lines = sorted((str(p.account_id), p.amount) for p in postings)
    return fingerprint(kind, lines, reference)


def add_outbox(session: AsyncSession, topic: str, payload: dict[str, Any]) -> OutboxEvent:
    event = OutboxEvent(topic=topic, payload=payload)
    session.add(event)
    return event


async def acquire_key_lock(session: AsyncSession, key: str) -> None:
    """Serialise concurrent requests that share an idempotency key (released at commit/rollback)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"{current_tenant()}:{key}"}
    )


async def find_transaction(session: AsyncSession, idempotency_key: str) -> JournalTransaction | None:
    return (
        await session.execute(
            select(JournalTransaction).where(JournalTransaction.idempotency_key == idempotency_key)
        )
    ).scalar_one_or_none()


def check_replay(existing: JournalTransaction, request_hash: str) -> None:
    if existing.request_hash != request_hash:
        raise IdempotencyConflict(
            "idempotency key was already used with a different request",
            transaction_id=str(existing.id),
        )


async def lock_accounts(session: AsyncSession, account_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Account]:
    """Lock rows in a globally consistent (ascending id) order. Re-locking in the same tx is a no-op."""
    ids = sorted(set(account_ids))
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(Account)
            .where(Account.id.in_(ids))
            .order_by(Account.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    found = {a.id: a for a in rows}
    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise NotFound("account not found", account_ids=missing)
    return found


async def post_transaction(
    session: AsyncSession,
    *,
    idempotency_key: str,
    kind: str,
    postings: Sequence[Posting],
    reference: str | None = None,
    events: Iterable[OutboxMessage] = (),
    request_hash: str | None = None,
) -> PostResult:
    """Post a balanced transaction inside the caller's DB transaction."""
    postings = [p for p in postings]
    if len(postings) < 2:
        raise UnbalancedTransaction("a transaction needs at least two postings")
    if any(p.amount == 0 for p in postings):
        raise UnbalancedTransaction("zero-amount postings are not allowed")
    if len({p.account_id for p in postings}) != len(postings):
        raise UnbalancedTransaction("each account may appear only once per transaction")
    if sum(p.amount for p in postings) != 0:
        raise UnbalancedTransaction("postings must sum to zero")

    request_hash = request_hash or postings_fingerprint(kind, postings, reference)

    await acquire_key_lock(session, idempotency_key)
    existing = await find_transaction(session, idempotency_key)
    if existing is not None:
        check_replay(existing, request_hash)
        return PostResult(existing, created=False)

    accounts = await lock_accounts(session, (p.account_id for p in postings))
    currencies = {a.currency for a in accounts.values()}
    if len(currencies) != 1:
        raise CurrencyMismatch("all accounts in a transaction must share one currency")

    # Validate everything before mutating anything.
    new_balances: dict[uuid.UUID, int] = {}
    for p in postings:
        acct = accounts[p.account_id]
        new_balance = acct.balance + p.amount
        if new_balance < 0 and not acct.allow_negative:
            raise InsufficientFunds(
                "insufficient funds",
                account_id=str(acct.id),
                balance=acct.balance,
                required=-p.amount,
            )
        new_balances[p.account_id] = new_balance

    tx = JournalTransaction(
        id=uuid.uuid4(),
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        kind=kind,
        reference=reference,
    )
    session.add(tx)
    await session.flush()  # tx row must exist before entries reference it

    lines: list[dict[str, Any]] = []
    for p in postings:
        acct = accounts[p.account_id]
        acct.balance = new_balances[p.account_id]
        session.add(
            Entry(transaction_id=tx.id, account_id=acct.id, amount=p.amount, balance_after=acct.balance)
        )
        lines.append(
            {
                "account_id": str(acct.id),
                "owner_id": acct.owner_id,
                "kind": str(acct.kind),
                "amount": p.amount,
                "balance_after": acct.balance,
            }
        )

    audience = sorted({a.owner_id for a in accounts.values() if a.kind == AccountKind.USER})
    add_outbox(
        session,
        "ledger.transaction.posted",
        {
            "transaction_id": str(tx.id),
            "kind": kind,
            "reference": reference,
            "currency": currencies.pop(),
            "entries": lines,
            "audience": audience,
        },
    )
    for ev in events:
        add_outbox(session, ev.topic, ev.payload)

    await session.flush()
    return PostResult(tx, created=True)


# ---------------------------------------------------------------- account helpers


async def get_or_create_account(
    session: AsyncSession,
    owner_id: str,
    kind: str,
    currency: str,
    *,
    allow_negative: bool = False,
) -> Account:
    await session.execute(
        pg_insert(Account)
        .values(id=uuid.uuid4(), owner_id=owner_id, kind=kind, currency=currency, allow_negative=allow_negative)
        .on_conflict_do_nothing(constraint="uq_account_owner_kind_currency")
    )
    return (
        await session.execute(
            select(Account).where(
                Account.owner_id == owner_id, Account.kind == kind, Account.currency == currency
            )
        )
    ).scalar_one()


async def get_account(session: AsyncSession, owner_id: str, kind: str, currency: str) -> Account:
    acct = (
        await session.execute(
            select(Account).where(
                Account.owner_id == owner_id, Account.kind == kind, Account.currency == currency
            )
        )
    ).scalar_one_or_none()
    if acct is None:
        raise NotFound("account not found", owner_id=owner_id, kind=str(kind), currency=currency)
    return acct


@dataclass(frozen=True)
class SystemAccounts:
    operator: Account
    escrow: Account
    external: Account


async def system_accounts(session: AsyncSession, currency: str) -> SystemAccounts:
    return SystemAccounts(
        operator=await get_or_create_account(session, SYSTEM_OWNER, AccountKind.OPERATOR, currency),
        escrow=await get_or_create_account(session, SYSTEM_OWNER, AccountKind.ESCROW, currency),
        external=await get_or_create_account(
            session, SYSTEM_OWNER, AccountKind.EXTERNAL, currency, allow_negative=True
        ),
    )


async def list_entries(
    session: AsyncSession, account_id: uuid.UUID, *, limit: int = 50, before_id: int | None = None
) -> list[Entry]:
    stmt = select(Entry).where(Entry.account_id == account_id)
    if before_id is not None:
        stmt = stmt.where(Entry.id < before_id)
    stmt = stmt.order_by(Entry.id.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


# ---------------------------------------------------------------- reconciliation


@dataclass(frozen=True)
class Reconciliation:
    currency: str
    trial_balance: int  # must be 0
    mismatched_accounts: list[str]  # balance != sum(entries)
    unbalanced_transactions: list[str]  # sum(entries) != 0

    @property
    def ok(self) -> bool:
        return self.trial_balance == 0 and not self.mismatched_accounts and not self.unbalanced_transactions


async def reconcile(session: AsyncSession, currency: str) -> Reconciliation:
    trial = (
        await session.execute(select(func.coalesce(func.sum(Account.balance), 0)).where(Account.currency == currency))
    ).scalar_one()

    entry_sums = (
        select(Entry.account_id, func.sum(Entry.amount).label("total")).group_by(Entry.account_id).subquery()
    )
    mismatched = (
        await session.execute(
            select(Account.id)
            .outerjoin(entry_sums, entry_sums.c.account_id == Account.id)
            .where(Account.currency == currency)
            .where(Account.balance != func.coalesce(entry_sums.c.total, 0))
        )
    ).scalars().all()

    unbalanced = (
        await session.execute(
            select(Entry.transaction_id).group_by(Entry.transaction_id).having(func.sum(Entry.amount) != 0)
        )
    ).scalars().all()

    return Reconciliation(
        currency=currency,
        trial_balance=int(trial),
        mismatched_accounts=[str(i) for i in mismatched],
        unbalanced_transactions=[str(i) for i in unbalanced],
    )
