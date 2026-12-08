from __future__ import annotations

import asyncio
import random

from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.errors import InsufficientFunds
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts

from ledger_core.testing import CURRENCY, balance_of, fund_user


async def _transfer(sm, src: str, dst: str, amount: int, key: str):
    async def work(s):
        a = await get_or_create_account(s, src, AccountKind.USER, CURRENCY)
        b = await get_or_create_account(s, dst, AccountKind.USER, CURRENCY)
        return await post_transaction(
            s, idempotency_key=key, kind="transfer", postings=[Posting(a.id, -amount), Posting(b.id, amount)]
        )

    return await run_in_transaction(sm, work)


async def _withdraw(sm, user: str, amount: int, key: str):
    async def work(s):
        a = await get_or_create_account(s, user, AccountKind.USER, CURRENCY)
        sys = await system_accounts(s, CURRENCY)
        return await post_transaction(
            s, idempotency_key=key, kind="withdrawal", postings=[Posting(a.id, -amount), Posting(sys.external.id, amount)]
        )

    return await run_in_transaction(sm, work)


async def test_concurrent_withdrawals_never_overdraw(sm) -> None:
    await fund_user(sm, "alice", 1_000)
    results = await asyncio.gather(
        *[_withdraw(sm, "alice", 30, f"wd-{i}") for i in range(50)], return_exceptions=True
    )
    ok = [r for r in results if not isinstance(r, Exception)]
    failed = [r for r in results if isinstance(r, Exception)]

    assert len(ok) == 33  # floor(1000 / 30)
    assert all(isinstance(e, InsufficientFunds) for e in failed)
    assert await balance_of(sm, "alice") == 10
    assert (await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))).ok


async def test_opposite_direction_transfers_do_not_deadlock(sm) -> None:
    # A->B and B->A concurrently would deadlock with naive lock ordering.
    await fund_user(sm, "a", 10_000)
    await fund_user(sm, "b", 10_000)
    tasks = []
    for i in range(60):
        src, dst = ("a", "b") if i % 2 else ("b", "a")
        tasks.append(_transfer(sm, src, dst, 7, f"t-{i}"))
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=30)

    assert not [r for r in results if isinstance(r, Exception)]
    assert await balance_of(sm, "a") + await balance_of(sm, "b") == 20_000
    assert await balance_of(sm, "a") == 10_000  # 30 each way
    assert (await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))).ok


async def test_random_transfer_storm_conserves_money(sm) -> None:
    users = [f"u{i}" for i in range(6)]
    for u in users:
        await fund_user(sm, u, 500)
    rnd = random.Random(42)
    tasks = []
    for i in range(150):
        src, dst = rnd.sample(users, 2)
        tasks.append(_transfer(sm, src, dst, rnd.randint(1, 200), f"storm-{i}"))
    results = await asyncio.gather(*tasks, return_exceptions=True)

    errors = [r for r in results if isinstance(r, Exception)]
    assert all(isinstance(e, InsufficientFunds) for e in errors)
    balances = [await balance_of(sm, u) for u in users]
    assert all(b >= 0 for b in balances)
    assert sum(balances) == 500 * len(users)
    assert (await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))).ok
