from __future__ import annotations

import asyncio
import random
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import update

from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.errors import IdempotencyConflict, InsufficientFunds, InvalidRequest, InvalidTransition
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import reconcile
from ledger_core.testing import ADMIN, api_client, auth_header, balance_of, fund_user, next_event
from points_predict.config import PointsSettings
from points_predict.models import Market, MarketState, Prediction, PredictionState
from points_predict.module import module
from points_predict.service import PointsService, compute_payouts

from .conftest import PTS, points_test_settings


def _pred(outcome: int, stake: int) -> Prediction:
    return Prediction(id=uuid.uuid4(), outcome=outcome, stake=stake)


# ------------------------------------------------------------------ pure pari-mutuel math


def test_payouts_are_proportional_and_conserve_the_pool() -> None:
    preds = [_pred(0, 100), _pred(0, 300), _pred(1, 600)]
    p = compute_payouts(preds, 0, rake_bp=0)
    assert p is not None
    assert list(p.shares.values()) == [250, 750] and p.rake == 0 and p.dust == 0


def test_rake_and_rounding_dust_go_to_the_sink() -> None:
    preds = [_pred(0, 1), _pred(0, 1), _pred(0, 1), _pred(1, 7)]
    p = compute_payouts(preds, 0, rake_bp=500)  # pool 10, rake 0 (floor of 0.5), distributable 10
    assert p is not None
    assert sum(p.shares.values()) + p.rake + p.dust == 10
    assert set(p.shares.values()) == {3} and p.dust == 1


def test_no_winner_means_refund() -> None:
    assert compute_payouts([_pred(1, 10)], 0, 0) is None


@pytest.mark.parametrize("seed", range(20))
def test_random_pools_always_balance(seed: int) -> None:
    rnd = random.Random(seed)
    preds = [_pred(rnd.randrange(3), rnd.randint(1, 10_000)) for _ in range(rnd.randint(1, 60))]
    win = rnd.randrange(3)
    rake = rnd.choice([0, 250, 1000])
    p = compute_payouts(preds, win, rake)
    pool = sum(x.stake for x in preds)
    if p is None:
        assert all(x.outcome != win for x in preds)
        return
    assert sum(p.shares.values()) + p.rake + p.dust == pool
    assert p.dust < max(1, len(p.shares))  # floor rounding loses < 1 point per winner


# ------------------------------------------------------------------ service against PostgreSQL


async def _open(sm, points: PointsService, **kw) -> Market:
    kw.setdefault("title", "Final: A vs B")
    kw.setdefault("outcomes", ["A", "B", "Draw"])
    return await run_in_transaction(sm, lambda s: points.open_market(s, **kw))


async def _predict(sm, points: PointsService, user: str, market_id, outcome: int, stake: int, key: str):
    return await run_in_transaction(
        sm,
        lambda s: points.predict(s, user_id=user, market_id=market_id, outcome=outcome, stake=stake,
                                 idempotency_key=key),
    )


async def test_resolve_pays_winners_and_empties_escrow(sm, points: PointsService) -> None:
    for u in ("a", "b", "c"):
        await fund_user(sm, u, 1_000, currency=PTS)
    m = await _open(sm, points, rake_bp=1_000)  # 10% points sink
    await _predict(sm, points, "a", m.id, 0, 100, "p-a-0001")
    await _predict(sm, points, "b", m.id, 0, 300, "p-b-0001")
    await _predict(sm, points, "c", m.id, 1, 600, "p-c-0001")

    with pytest.raises(InvalidTransition):  # must close first
        await run_in_transaction(sm, lambda s: points.resolve_market(s, m.id, 0))
    await run_in_transaction(sm, lambda s: points.close_market(s, m.id))
    with pytest.raises(InvalidTransition):
        await _predict(sm, points, "a", m.id, 0, 10, "p-a-0002")

    await run_in_transaction(sm, lambda s: points.resolve_market(s, m.id, 0))
    # pool 1000, rake 100, distributable 900 split 1:3
    assert await balance_of(sm, "a", currency=PTS) == 900 + 225
    assert await balance_of(sm, "b", currency=PTS) == 700 + 675
    assert await balance_of(sm, "c", currency=PTS) == 400
    assert await balance_of(sm, f"market:{m.id}", AccountKind.ESCROW, PTS) == 0
    assert await balance_of(sm, "system", AccountKind.OPERATOR, PTS) == 100
    assert (await run_in_transaction(sm, lambda s: reconcile(s, PTS))).ok

    preds = await run_in_transaction(sm, lambda s: points.predictions(s, m.id))
    assert sorted(str(p.state) for p in preds) == ["lost", "won", "won"]
    with pytest.raises(InvalidTransition):  # exactly once
        await run_in_transaction(sm, lambda s: points.resolve_market(s, m.id, 1))


async def test_no_winner_and_void_refund_everyone(sm, points: PointsService) -> None:
    await fund_user(sm, "a", 500, currency=PTS)
    m1 = await _open(sm, points)
    await _predict(sm, points, "a", m1.id, 1, 200, "p-1-00001")
    await run_in_transaction(sm, lambda s: points.close_market(s, m1.id))
    await run_in_transaction(sm, lambda s: points.resolve_market(s, m1.id, 0))
    assert await balance_of(sm, "a", currency=PTS) == 500

    m2 = await _open(sm, points)
    await _predict(sm, points, "a", m2.id, 0, 300, "p-2-00001")
    await run_in_transaction(sm, lambda s: points.void_market(s, m2.id))
    assert await balance_of(sm, "a", currency=PTS) == 500
    preds = await run_in_transaction(sm, lambda s: points.predictions(s, m2.id))
    assert all(p.state == PredictionState.REFUNDED for p in preds)


async def test_closing_time_is_enforced(sm, points: PointsService) -> None:
    await fund_user(sm, "a", 500, currency=PTS)
    m = await _open(sm, points, closes_at=datetime.now(UTC) + timedelta(hours=1))
    await run_in_transaction(
        sm, lambda s: s.execute(update(Market).where(Market.id == m.id).values(closes_at=datetime.now(UTC)))
    )
    with pytest.raises(InvalidTransition):
        await _predict(sm, points, "a", m.id, 0, 10, "p-late-001")
    with pytest.raises(InvalidRequest):
        await _open(sm, points, closes_at=datetime.now(UTC) - timedelta(seconds=1))


async def test_concurrent_predictions_are_safe_and_idempotent(sm, points: PointsService) -> None:
    users = [f"u{i}" for i in range(8)]
    for u in users:
        await fund_user(sm, u, 500, currency=PTS)
    m = await _open(sm, points)

    tasks = [_predict(sm, points, u, m.id, i % 3, 150, f"k-{u}-{i:03d}") for u in users for i in range(5)]
    tasks += [_predict(sm, points, "u0", m.id, 0, 150, "k-u0-000") for _ in range(5)]  # duplicates
    results = await asyncio.gather(*tasks, return_exceptions=True)
    errors = [r for r in results if isinstance(r, Exception)]
    assert all(isinstance(e, InsufficientFunds) for e in errors)

    preds = await run_in_transaction(sm, lambda s: points.predictions(s, m.id))
    assert len({p.placed_tx_id for p in preds}) == len(preds)
    assert all(sum(p.stake for p in preds if p.user_id == u) <= 500 for u in users)
    assert await balance_of(sm, f"market:{m.id}", AccountKind.ESCROW, PTS) == sum(p.stake for p in preds)

    with pytest.raises(IdempotencyConflict):
        await _predict(sm, points, "u0", m.id, 1, 150, "k-u0-000")

    await run_in_transaction(sm, lambda s: points.close_market(s, m.id))
    await run_in_transaction(sm, lambda s: points.resolve_market(s, m.id, 2))
    users_total = sum([await balance_of(sm, u, currency=PTS) for u in users])
    dust = await balance_of(sm, "system", AccountKind.OPERATOR, PTS)  # rounding remainder (rake is 0)
    assert users_total + dust == 8 * 500 and 0 <= dust < 8
    assert (await run_in_transaction(sm, lambda s: reconcile(s, PTS))).ok


async def test_daily_bonus_once_per_day(sm, points: PointsService) -> None:
    day = date(2026, 12, 9)
    first = await run_in_transaction(sm, lambda s: points.claim_daily_bonus(s, "a", day))
    again = await run_in_transaction(sm, lambda s: points.claim_daily_bonus(s, "a", day))
    nxt = await run_in_transaction(sm, lambda s: points.claim_daily_bonus(s, "a", day + timedelta(days=1)))
    assert first.created and not again.created and nxt.created
    assert await balance_of(sm, "a", currency=PTS) == 200


# ------------------------------------------------------------------ API


async def test_market_flow_via_api(api) -> None:
    client, app = api
    hub = app.state.hub
    async with hub.subscription(user_id=None) as public, hub.subscription(user_id="alice") as alice:
        assert (await client.post("/v1/points/daily-bonus", headers=auth_header("alice"))).json()["created"]
        replay = await client.post("/v1/points/daily-bonus", headers=auth_header("alice"))
        assert replay.headers["Idempotent-Replayed"] == "true"
        await client.post("/v1/admin/deposits", json={"user_id": "bob", "amount": 100},
                          headers={**ADMIN, "Idempotency-Key": "grant-bob-1"})

        m = (await client.post("/v1/admin/markets", json={"title": "Who wins?", "outcomes": ["Red", "Blue"]},
                               headers=ADMIN)).json()
        await next_event(public, "market.opened")

        for user, outcome, stake in (("alice", 0, 60), ("bob", 1, 20)):
            r = await client.post(f"/v1/markets/{m['id']}/predictions", json={"outcome": outcome, "stake": stake},
                                  headers={**auth_header(user), "Idempotency-Key": f"pred-{user}-01"})
            assert r.status_code == 200, r.text
        await next_event(alice, "prediction.placed")

        view = (await client.get(f"/v1/markets/{m['id']}")).json()
        assert view["pools"] == [60, 20] and view["implied_multiplier"] == [1.3333, 4.0]

        await client.post(f"/v1/admin/markets/{m['id']}/close", headers=ADMIN)
        res = await client.post(f"/v1/admin/markets/{m['id']}/resolve", json={"winning_outcome": 0}, headers=ADMIN)
        assert res.json()["state"] == "resolved"
        await next_event(public, "market.resolved")
        settled = await next_event(alice, "prediction.settled")
        assert settled["payload"]["payout"] == 80 and "audience" not in settled["payload"]

        board = (await client.get("/v1/points/leaderboard")).json()
        assert board[0] == {"user_id": "alice", "balance": 120}

        # points are free-to-play: they can never leave the system or change hands
        wd = await client.post("/v1/withdrawals", json={"amount": 1},
                               headers={**auth_header("alice"), "Idempotency-Key": "wd-alice-01"})
        tr = await client.post("/v1/transfers", json={"to_user_id": "bob", "amount": 1},
                               headers={**auth_header("alice"), "Idempotency-Key": "tr-alice-01"})
        assert wd.status_code == 422 and tr.status_code == 422


async def test_module_refuses_to_start_with_cashable_points(engine) -> None:
    with pytest.raises(RuntimeError, match="NON_CASHABLE"):
        async with api_client(modules=[module(PointsSettings())], settings=points_test_settings(non_cashable_currencies=[])):
            pass


async def test_markets_are_tenant_isolated(sm, points: PointsService) -> None:
    from ledger_core.ledger.errors import NotFound

    m = await run_in_transaction(sm, lambda s: points.open_market(s, title="t", outcomes=["a", "b"]), tenant="acme")
    with pytest.raises(NotFound):
        await run_in_transaction(sm, lambda s: points.get_market(s, m.id), tenant="globex")
    assert (await run_in_transaction(sm, lambda s: points.get_market(s, m.id), tenant="acme")).id == m.id


async def test_player_page_and_listing_endpoints(api) -> None:
    client, _ = api
    page = await client.get("/play")
    assert page.status_code == 200 and "Matchday Picks" in page.text and 'window.PP_MODE = "live"' in page.text
    assert "frame-ancestors" in page.headers["content-security-policy"]

    await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 300},
                      headers={**ADMIN, "Idempotency-Key": "grant-alice-1"})
    a = (await client.post("/v1/admin/markets", json={"title": "A?", "outcomes": ["x", "y"]}, headers=ADMIN)).json()
    b = (await client.post("/v1/admin/markets", json={"title": "B?", "outcomes": ["p", "q", "r"]}, headers=ADMIN)).json()
    await client.post(f"/v1/markets/{a['id']}/predictions", json={"outcome": 1, "stake": 40},
                      headers={**auth_header("alice"), "Idempotency-Key": "pick-a-0001"})
    await client.post(f"/v1/admin/markets/{b['id']}/close", headers=ADMIN)

    every = (await client.get("/v1/markets")).json()
    assert {m["title"] for m in every} == {"A?", "B?"}
    assert next(m for m in every if m["id"] == a["id"])["pools"] == [0, 40]
    only_open = (await client.get("/v1/markets?state=open")).json()
    assert [m["title"] for m in only_open] == ["A?"]
    assert (await client.get("/v1/markets?state=bogus")).status_code == 422

    mine = (await client.get("/v1/points/me/predictions", headers=auth_header("alice"))).json()
    assert len(mine) == 1 and mine[0]["market_title"] == "A?" and mine[0]["outcome_label"] == "y"
    assert mine[0]["market_state"] == "open" and mine[0]["stake"] == 40
    assert (await client.get("/v1/points/me/predictions")).status_code == 401
