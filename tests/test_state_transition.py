from __future__ import annotations

import itertools

import pytest

from app.engine.service import GameEngine
from app.ledger.db import run_in_transaction
from app.ledger.errors import InvalidTransition
from app.ledger.models import AccountKind
from app.ledger.state_machine import (
    BET_TRANSITIONS,
    ROUND_TRANSITIONS,
    BetState,
    RoundState,
    can_transition,
    ensure_transition,
    is_terminal,
)

from .conftest import CURRENCY, balance_of, fund_house, fund_user

ALLOWED_ROUND = {
    (RoundState.OPEN, RoundState.LOCKED),
    (RoundState.OPEN, RoundState.CANCELLED),
    (RoundState.LOCKED, RoundState.SETTLED),
    (RoundState.LOCKED, RoundState.CANCELLED),
}


@pytest.mark.parametrize("current,new", list(itertools.product(RoundState, RoundState)))
def test_round_transition_table_is_exact(current: RoundState, new: RoundState) -> None:
    assert can_transition(current, new) == ((current, new) in ALLOWED_ROUND)


@pytest.mark.parametrize("current,new", list(itertools.product(BetState, BetState)))
def test_bet_transitions_only_from_placed(current: BetState, new: BetState) -> None:
    expected = current is BetState.PLACED and new is not BetState.PLACED
    assert can_transition(current, new) == expected


def test_terminal_states() -> None:
    assert {s for s in RoundState if is_terminal(s)} == {RoundState.SETTLED, RoundState.CANCELLED}
    assert {s for s in BetState if is_terminal(s)} == {BetState.WON, BetState.LOST, BetState.REFUNDED}
    assert set(ROUND_TRANSITIONS) == set(RoundState) and set(BET_TRANSITIONS) == set(BetState)


def test_cross_machine_transition_rejected() -> None:
    assert not can_transition(RoundState.OPEN, BetState.WON)  # type: ignore[arg-type]
    with pytest.raises(InvalidTransition):
        ensure_transition(RoundState.SETTLED, RoundState.OPEN)


async def test_engine_enforces_round_lifecycle(sm) -> None:
    engine = GameEngine()
    await fund_house(sm, 1_000_000)
    await fund_user(sm, "alice", 10_000)

    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))

    with pytest.raises(InvalidTransition):  # cannot settle before locking
        await run_in_transaction(sm, lambda s: engine.settle_round(s, rnd.id))

    await run_in_transaction(
        sm,
        lambda s: engine.place_bet(s, user_id="alice", round_id=rnd.id, stake=100, target=5_000,
                                   client_seed="seed1", idempotency_key="k-000001"),
    )
    await run_in_transaction(sm, lambda s: engine.lock_round(s, rnd.id))

    with pytest.raises(InvalidTransition):  # betting closed once locked
        await run_in_transaction(
            sm,
            lambda s: engine.place_bet(s, user_id="alice", round_id=rnd.id, stake=100, target=5_000,
                                       client_seed="seed2", idempotency_key="k-000002"),
        )
    with pytest.raises(InvalidTransition):  # cannot lock twice
        await run_in_transaction(sm, lambda s: engine.lock_round(s, rnd.id))

    settled = await run_in_transaction(sm, lambda s: engine.settle_round(s, rnd.id))
    assert settled.state is RoundState.SETTLED and settled.result is not None

    for op in (engine.settle_round, engine.cancel_round, engine.lock_round):
        with pytest.raises(InvalidTransition):  # terminal
            await run_in_transaction(sm, lambda s, op=op: op(s, rnd.id))

    bets = await run_in_transaction(sm, lambda s: engine.round_bets(s, rnd.id))
    assert len(bets) == 1 and bets[0].state in (BetState.WON, BetState.LOST)
    assert await balance_of(sm, "system", AccountKind.ESCROW) == 0


async def test_cancel_refunds_every_bet(sm) -> None:
    engine = GameEngine()
    await fund_house(sm, 1_000_000)
    for u in ("a", "b"):
        await fund_user(sm, u, 1_000)

    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))
    for u, target in (("a", 500), ("b", 9_000)):
        await run_in_transaction(
            sm,
            lambda s, u=u, target=target: engine.place_bet(
                s, user_id=u, round_id=rnd.id, stake=400, target=target, client_seed=u, idempotency_key=f"bet-{u}-1"
            ),
        )
    assert await balance_of(sm, "a") == 600

    await run_in_transaction(sm, lambda s: engine.cancel_round(s, rnd.id))
    assert await balance_of(sm, "a") == 1_000
    assert await balance_of(sm, "b") == 1_000
    assert await balance_of(sm, "system", AccountKind.HOUSE) == 1_000_000
    assert await balance_of(sm, "system", AccountKind.ESCROW) == 0
    bets = await run_in_transaction(sm, lambda s: engine.round_bets(s, rnd.id))
    assert all(b.state is BetState.REFUNDED for b in bets)
