from __future__ import annotations

import asyncio
import random

from app.engine.service import GameEngine
from app.ledger.db import run_in_transaction
from app.ledger.errors import InsufficientFunds, InvalidTransition
from app.ledger.models import AccountKind
from app.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts
from app.ledger.state_machine import BetState

from .conftest import CURRENCY, balance_of, fund_house, fund_user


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


async def test_concurrent_bets_lock_and_settle_keep_books_balanced(sm) -> None:
    engine = GameEngine()
    house_start = 10_000_000
    await fund_house(sm, house_start)
    users = [f"p{i}" for i in range(10)]
    for u in users:
        await fund_user(sm, u, 1_000)

    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))

    async def bet(u: str, i: int):
        return await run_in_transaction(
            sm,
            lambda s: engine.place_bet(s, user_id=u, round_id=rnd.id, stake=150, target=4_000 + 100 * i,
                                       client_seed=f"{u}-{i}", idempotency_key=f"bet-{u}-{i:04d}"),
        )

    async def lock_later():
        await asyncio.sleep(0.05)
        return await run_in_transaction(sm, lambda s: engine.lock_round(s, rnd.id))

    bet_tasks = [bet(u, i) for u in users for i in range(8)]  # 8*150 > 1000 -> some must fail
    results = await asyncio.gather(*bet_tasks, lock_later(), return_exceptions=True)
    bet_results, lock_result = results[:-1], results[-1]
    assert not isinstance(lock_result, Exception)

    placed = [r for r in bet_results if not isinstance(r, Exception)]
    errors = [r for r in bet_results if isinstance(r, Exception)]
    assert all(isinstance(e, (InsufficientFunds, InvalidTransition)) for e in errors)
    for u in users:
        assert await balance_of(sm, u) >= 0

    # escrow holds exactly the potential payouts of open bets
    escrow = await balance_of(sm, "system", AccountKind.ESCROW)
    assert escrow == sum(b.potential_payout for b, _ in placed)

    settled = await run_in_transaction(sm, lambda s: engine.settle_round(s, rnd.id))
    bets = await run_in_transaction(sm, lambda s: engine.round_bets(s, rnd.id))
    assert len(bets) == len(placed)
    assert all(b.state in (BetState.WON, BetState.LOST) for b in bets)
    assert all((b.state is BetState.WON) == (settled.result < b.target) for b in bets)

    assert await balance_of(sm, "system", AccountKind.ESCROW) == 0
    paid = sum(b.payout or 0 for b in bets)
    staked = sum(b.stake for b in bets)
    assert await balance_of(sm, "system", AccountKind.HOUSE) == house_start + staked - paid
    assert (await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))).ok
