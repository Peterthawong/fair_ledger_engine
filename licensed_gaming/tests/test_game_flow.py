from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.errors import IdempotencyConflict, InsufficientFunds, InvalidTransition
from ledger_core.ledger.models import AccountKind, Entry
from ledger_core.ledger.service import reconcile
from ledger_core.testing import (
    ADMIN,
    CURRENCY,
    auth_header,
    balance_of,
    fund_operator,
    fund_user,
    next_event,
)
from licensed_gaming import rng
from licensed_gaming.engine import GameEngine
from licensed_gaming.models import Bet, BetState

GEO = {"CF-IPCountry": "DE"}


async def _count(sm, model) -> int:
    return await run_in_transaction(sm, lambda s: s.scalar(select(func.count()).select_from(model)))


async def test_bet_replay_returns_original_bet_even_after_lock(sm) -> None:
    engine = GameEngine()
    await fund_operator(sm, 1_000_000)
    await fund_user(sm, "alice", 1_000)
    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))

    def place(stake: int = 100):
        return run_in_transaction(
            sm,
            lambda s: engine.place_bet(s, user_id="alice", round_id=rnd.id, stake=stake, target=5_000,
                                       client_seed="abc", idempotency_key="bet-key-1"),
        )

    (b1, c1), (b2, c2) = await asyncio.gather(place(), place())
    assert {c1, c2} == {True, False} and b1.id == b2.id
    assert await _count(sm, Bet) == 1
    assert await balance_of(sm, "alice") == 900

    await run_in_transaction(sm, lambda s: engine.lock_round(s, rnd.id))
    b3, c3 = await place()  # client retry after round locked
    assert not c3 and b3.id == b1.id

    with pytest.raises(IdempotencyConflict):
        await place(stake=200)


async def test_settlement_is_exactly_once(sm) -> None:
    engine = GameEngine()
    await fund_operator(sm, 1_000_000)
    await fund_user(sm, "alice", 1_000)
    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))
    await run_in_transaction(
        sm,
        lambda s: engine.place_bet(s, user_id="alice", round_id=rnd.id, stake=100, target=5_000,
                                   client_seed="abc", idempotency_key="bet-key-1"),
    )
    await run_in_transaction(sm, lambda s: engine.lock_round(s, rnd.id))
    entries_before = await _count(sm, Entry)

    results = await asyncio.gather(
        *[run_in_transaction(sm, lambda s: engine.settle_round(s, rnd.id)) for _ in range(5)],
        return_exceptions=True,
    )
    ok = [r for r in results if not isinstance(r, Exception)]
    assert len(ok) == 1  # the rest hit InvalidTransition (already settled)
    assert await _count(sm, Entry) == entries_before + 2
    rec = await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))
    assert rec.ok

async def test_concurrent_bets_lock_and_settle_keep_books_balanced(sm) -> None:
    engine = GameEngine()
    operator_start = 10_000_000
    await fund_operator(sm, operator_start)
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
    assert await balance_of(sm, "system", AccountKind.OPERATOR) == operator_start + staked - paid
    assert (await run_in_transaction(sm, lambda s: reconcile(s, CURRENCY))).ok

async def test_full_round_via_api(api) -> None:
    client, app = api
    hub: EventHub = app.state.hub

    # operator marks alice as KYC-verified (deposits and bets are blocked until then)
    kyc = await client.put("/v1/admin/gaming/players/alice", json={"kyc_status": "verified", "country": "DE"},
                           headers=ADMIN)
    assert kyc.status_code == 200

    async with hub.subscription(user_id="alice") as alice_stream, hub.subscription(user_id=None, topics=("round.",)) as public:
        r = await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 1_000},
                              headers={**ADMIN, "Idempotency-Key": "dep-alice-1"})
        assert r.status_code == 200 and r.json()["balance"] == 1_000
        r2 = await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 1_000},
                               headers={**ADMIN, "Idempotency-Key": "dep-alice-1"})
        assert r2.json()["transaction_id"] == r.json()["transaction_id"]
        assert r2.headers["Idempotent-Replayed"] == "true"

        assert (await client.post("/v1/admin/operator/fund", json={"amount": 1_000_000},
                                  headers={**ADMIN, "Idempotency-Key": "operator-fund-1"})).status_code == 200

        rnd = (await client.post("/v1/admin/rounds", json={}, headers=ADMIN)).json()
        assert rnd["server_seed"] is None and len(rnd["server_seed_hash"]) == 64
        await next_event(public, "round.opened")

        bet_body = {"stake": 200, "target": 5_000, "client_seed": "alice-lucky"}
        missing_key = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body, headers={**auth_header("alice"), **GEO})
        assert missing_key.status_code == 400
        unauth = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body, headers={**GEO, "Idempotency-Key": "bet-0001"})
        assert unauth.status_code == 401

        bet = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                headers={**auth_header("alice"), **GEO, "Idempotency-Key": "bet-0001"})
        assert bet.status_code == 200, bet.text
        assert bet.json()["potential_payout"] == 396
        replay = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                   headers={**auth_header("alice"), **GEO, "Idempotency-Key": "bet-0001"})
        assert replay.json()["id"] == bet.json()["id"] and replay.headers["Idempotent-Replayed"] == "true"
        conflict = await client.post(f"/v1/rounds/{rnd['id']}/bets", json={**bet_body, "stake": 201},
                                     headers={**auth_header("alice"), **GEO, "Idempotency-Key": "bet-0001"})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
        await next_event(alice_stream, "bet.placed")

        me = (await client.get("/v1/accounts/me", headers=auth_header("alice"))).json()
        assert me["balance"] == 800

        # mid-round, the seed must stay secret
        assert (await client.get(f"/v1/rounds/{rnd['id']}/verify")).json()["server_seed"] is None

        locked = (await client.post(f"/v1/admin/rounds/{rnd['id']}/lock", headers=ADMIN)).json()
        assert locked["state"] == "locked" and locked["client_seed"]
        late = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                 headers={**auth_header("alice"), **GEO, "Idempotency-Key": "bet-0002"})
        assert late.status_code == 409

        settled = (await client.post(f"/v1/admin/rounds/{rnd['id']}/settle", headers=ADMIN)).json()
        assert settled["state"] == "settled" and settled["server_seed"]
        event = await next_event(public, "round.settled")
        assert event["payload"]["server_seed"] == settled["server_seed"]
        bet_event = await next_event(alice_stream, "bet.settled")
        assert "audience" not in bet_event["payload"]

        verify = (await client.get(f"/v1/rounds/{rnd['id']}/verify")).json()
        assert verify["verified"] == {
            "commitment_ok": True, "client_seed_ok": True, "result_ok": True, "recomputed_result": settled["result"],
        }
        # independent re-computation, as a player would do
        assert rng.commit(settled["server_seed"]) == rnd["server_seed_hash"]
        assert rng.roll(settled["server_seed"], settled["client_seed"], settled["nonce"]) == settled["result"]

        won = settled["result"] < 5_000
        me = (await client.get("/v1/accounts/me", headers=auth_header("alice"))).json()
        assert me["balance"] == (800 + 396 if won else 800)

        rec = (await client.get("/v1/admin/reconciliation", headers=ADMIN)).json()
        assert rec["ok"] and rec["trial_balance"] == 0

        assert (await client.get("/v1/admin/reconciliation")).status_code == 403
        assert (await client.get(f"/v1/rounds/{uuid.uuid4()}")).status_code == 404


