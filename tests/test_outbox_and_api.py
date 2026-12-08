from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.engine import rng
from app.engine.outbox import OutboxWorker
from app.engine.publisher import Envelope, InMemoryEventBus
from app.gateway.auth import issue_token
from app.gateway.hub import EventHub
from app.ledger.db import run_in_transaction
from app.ledger.models import OutboxEvent
from app.main import create_app

from .conftest import CURRENCY, TEST_DB_URL, fund_user

ADMIN = {"X-Admin-Key": "test-admin"}


class FlakyBus(InMemoryEventBus):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def publish(self, topic: str, envelope: Envelope) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("bus down")
        await super().publish(topic, envelope)


async def test_outbox_written_atomically_and_relayed_in_order(sm) -> None:
    await fund_user(sm, "alice", 500)
    bus = InMemoryEventBus()
    worker = OutboxWorker(sm, bus, batch_size=1)

    assert await worker.drain() >= 1
    assert [e["sequence"] for e in bus.published] == sorted(e["sequence"] for e in bus.published)
    assert any(e["topic"] == "ledger.transaction.posted" for e in bus.published)
    assert await worker.run_once() == 0  # nothing left


async def test_outbox_retries_after_bus_failure(sm) -> None:
    await fund_user(sm, "alice", 500)
    bus = FlakyBus(failures=2)
    worker = OutboxWorker(sm, bus)

    assert await worker.run_once() == 0
    assert await worker.run_once() == 0
    assert await worker.run_once() >= 1
    rows = await run_in_transaction(sm, lambda s: s.scalars(select(OutboxEvent)))
    rows = list(rows)
    assert all(r.published_at is not None for r in rows)
    assert rows[0].attempts == 2 and "bus down" in (rows[0].last_error or "")


async def test_hub_routes_private_events_only_to_audience() -> None:
    bus = InMemoryEventBus()
    hub = EventHub(bus)
    task = asyncio.create_task(hub.run())
    await hub.ready.wait()
    try:
        async with (
            hub.subscription(user_id="alice") as alice,
            hub.subscription(user_id="bob") as bob,
            hub.subscription(user_id=None) as anon,
        ):
            await bus.publish("bet.placed", {"event_id": "1", "topic": "bet.placed", "payload": {"audience": ["alice"]}})
            await bus.publish("round.opened", {"event_id": "2", "topic": "round.opened", "payload": {"x": 1}})
            await asyncio.sleep(0.05)

            got = {name: [] for name in ("alice", "bob", "anon")}
            for name, sub in (("alice", alice), ("bob", bob), ("anon", anon)):
                while not sub.queue.empty():
                    got[name].append(sub.queue.get_nowait()["event_id"])
            assert got == {"alice": ["1", "2"], "bob": ["2"], "anon": ["2"]}
    finally:
        task.cancel()


# ------------------------------------------------------------------ end-to-end API


@pytest.fixture
async def api(engine) -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    settings = Settings(
        database_url=TEST_DB_URL,
        auto_create_schema=False,
        redis_url=None,
        token_secret="test-secret",
        admin_api_key="test-admin",
        outbox_poll_interval=0.02,
    )
    app = create_app(settings, bus=InMemoryEventBus())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app


def _auth(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_token(user, 'test-secret')}"}


async def _next_event(sub, topic: str, timeout: float = 3.0) -> Envelope:
    async def wait() -> Envelope:
        while True:
            env = await sub.next()
            if env and env["topic"] == topic:
                return env

    return await asyncio.wait_for(wait(), timeout)


async def test_full_round_via_api(api) -> None:
    client, app = api
    hub: EventHub = app.state.hub

    async with hub.subscription(user_id="alice") as alice_stream, hub.subscription(user_id=None, topics=("round.",)) as public:
        r = await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 1_000},
                              headers={**ADMIN, "Idempotency-Key": "dep-alice-1"})
        assert r.status_code == 200 and r.json()["balance"] == 1_000
        r2 = await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 1_000},
                               headers={**ADMIN, "Idempotency-Key": "dep-alice-1"})
        assert r2.json()["transaction_id"] == r.json()["transaction_id"]
        assert r2.headers["Idempotent-Replayed"] == "true"

        assert (await client.post("/v1/admin/house/fund", json={"amount": 1_000_000},
                                  headers={**ADMIN, "Idempotency-Key": "house-fund-1"})).status_code == 200

        rnd = (await client.post("/v1/admin/rounds", json={}, headers=ADMIN)).json()
        assert rnd["server_seed"] is None and len(rnd["server_seed_hash"]) == 64
        await _next_event(public, "round.opened")

        bet_body = {"stake": 200, "target": 5_000, "client_seed": "alice-lucky"}
        missing_key = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body, headers=_auth("alice"))
        assert missing_key.status_code == 400
        unauth = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body, headers={"Idempotency-Key": "bet-0001"})
        assert unauth.status_code == 401

        bet = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                headers={**_auth("alice"), "Idempotency-Key": "bet-0001"})
        assert bet.status_code == 200, bet.text
        assert bet.json()["potential_payout"] == 396
        replay = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                   headers={**_auth("alice"), "Idempotency-Key": "bet-0001"})
        assert replay.json()["id"] == bet.json()["id"] and replay.headers["Idempotent-Replayed"] == "true"
        conflict = await client.post(f"/v1/rounds/{rnd['id']}/bets", json={**bet_body, "stake": 201},
                                     headers={**_auth("alice"), "Idempotency-Key": "bet-0001"})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
        await _next_event(alice_stream, "bet.placed")

        me = (await client.get("/v1/accounts/me", headers=_auth("alice"))).json()
        assert me["balance"] == 800

        # mid-round, the seed must stay secret
        assert (await client.get(f"/v1/rounds/{rnd['id']}/verify")).json()["server_seed"] is None

        locked = (await client.post(f"/v1/admin/rounds/{rnd['id']}/lock", headers=ADMIN)).json()
        assert locked["state"] == "locked" and locked["client_seed"]
        late = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=bet_body,
                                 headers={**_auth("alice"), "Idempotency-Key": "bet-0002"})
        assert late.status_code == 409

        settled = (await client.post(f"/v1/admin/rounds/{rnd['id']}/settle", headers=ADMIN)).json()
        assert settled["state"] == "settled" and settled["server_seed"]
        event = await _next_event(public, "round.settled")
        assert event["payload"]["server_seed"] == settled["server_seed"]
        bet_event = await _next_event(alice_stream, "bet.settled")
        assert "audience" not in bet_event["payload"]

        verify = (await client.get(f"/v1/rounds/{rnd['id']}/verify")).json()
        assert verify["verified"] == {
            "commitment_ok": True, "client_seed_ok": True, "result_ok": True, "recomputed_result": settled["result"],
        }
        # independent re-computation, as a player would do
        assert rng.commit(settled["server_seed"]) == rnd["server_seed_hash"]
        assert rng.roll(settled["server_seed"], settled["client_seed"], settled["nonce"]) == settled["result"]

        won = settled["result"] < 5_000
        me = (await client.get("/v1/accounts/me", headers=_auth("alice"))).json()
        assert me["balance"] == (800 + 396 if won else 800)

        rec = (await client.get("/v1/admin/reconciliation", headers=ADMIN)).json()
        assert rec["ok"] and rec["trial_balance"] == 0

        assert (await client.get("/v1/admin/reconciliation")).status_code == 403
        assert (await client.get(f"/v1/rounds/{uuid.uuid4()}")).status_code == 404


async def test_withdraw_and_transfer_via_api(api) -> None:
    client, _ = api
    await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 500},
                      headers={**ADMIN, "Idempotency-Key": "dep-a-0001"})
    await client.post("/v1/accounts", json={}, headers=_auth("bob"))

    t = await client.post("/v1/transfers", json={"to_user_id": "bob", "amount": 200},
                          headers={**_auth("alice"), "Idempotency-Key": "tr-000001"})
    assert t.status_code == 200 and t.json()["balance"] == 300

    too_much = await client.post("/v1/withdrawals", json={"amount": 301},
                                 headers={**_auth("alice"), "Idempotency-Key": "wd-000001"})
    assert too_much.status_code == 422 and too_much.json()["error"]["code"] == "insufficient_funds"

    ok = await client.post("/v1/withdrawals", json={"amount": 300},
                           headers={**_auth("alice"), "Idempotency-Key": "wd-000002"})
    assert ok.json()["balance"] == 0

    entries = (await client.get("/v1/accounts/me/entries", headers=_auth("bob"))).json()
    assert [e["amount"] for e in entries] == [200]
    assert (await client.get("/v1/accounts/me", headers={"Authorization": "Bearer bob.forged"})).status_code == 401
    assert CURRENCY == "THB"
