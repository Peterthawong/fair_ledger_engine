from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.errors import IdempotencyConflict, UnbalancedTransaction
from ledger_core.ledger.models import AccountKind, JournalTransaction
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts

from ledger_core.testing import CURRENCY, balance_of, fund_user


async def _count(sm, model) -> int:
    return await run_in_transaction(sm, lambda s: s.scalar(select(func.count()).select_from(model)))


async def _withdraw(sm, user: str, amount: int, key: str):
    async def work(s):
        acct = await get_or_create_account(s, user, AccountKind.USER, CURRENCY)
        sys = await system_accounts(s, CURRENCY)
        return await post_transaction(
            s, idempotency_key=key, kind="withdrawal",
            postings=[Posting(acct.id, -amount), Posting(sys.external.id, amount)],
        )

    return await run_in_transaction(sm, work)


async def test_replay_returns_same_transaction_and_moves_money_once(sm) -> None:
    await fund_user(sm, "alice", 1_000)
    first = await _withdraw(sm, "alice", 300, "wd-1")
    second = await _withdraw(sm, "alice", 300, "wd-1")

    assert first.created and not second.created
    assert first.transaction.id == second.transaction.id
    assert await balance_of(sm, "alice") == 700


async def test_same_key_different_payload_conflicts(sm) -> None:
    await fund_user(sm, "alice", 1_000)
    await _withdraw(sm, "alice", 300, "wd-1")
    with pytest.raises(IdempotencyConflict):
        await _withdraw(sm, "alice", 301, "wd-1")
    assert await balance_of(sm, "alice") == 700


async def test_concurrent_duplicates_post_exactly_once(sm) -> None:
    await fund_user(sm, "alice", 1_000)
    before = await _count(sm, JournalTransaction)

    results = await asyncio.gather(*[_withdraw(sm, "alice", 100, "wd-race") for _ in range(25)])

    assert sum(r.created for r in results) == 1
    assert len({r.transaction.id for r in results}) == 1
    assert await _count(sm, JournalTransaction) == before + 1
    assert await balance_of(sm, "alice") == 900


async def test_unbalanced_and_invalid_postings_rejected(sm) -> None:
    await fund_user(sm, "alice", 1_000)

    async def bad(postings):
        async def work(s):
            return await post_transaction(s, idempotency_key="bad", kind="x", postings=postings)

        return await run_in_transaction(sm, work)

    async def ids(s):
        a = await get_or_create_account(s, "alice", AccountKind.USER, CURRENCY)
        sys = await system_accounts(s, CURRENCY)
        return a.id, sys.external.id

    alice, ext = await run_in_transaction(sm, ids)
    for postings in (
        [Posting(alice, -10), Posting(ext, 9)],  # does not sum to zero
        [Posting(alice, -10)],  # single leg
        [Posting(alice, 0), Posting(ext, 0)],  # zero amounts
        [Posting(alice, -5), Posting(alice, 5)],  # same account twice
    ):
        with pytest.raises(UnbalancedTransaction):
            await bad(postings)
    rec = await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))
    assert rec.ok
