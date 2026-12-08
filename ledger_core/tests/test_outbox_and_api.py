from __future__ import annotations

import asyncio

from sqlalchemy import select

from ledger_core.events.hub import EventHub
from ledger_core.events.outbox import OutboxWorker
from ledger_core.events.publisher import Envelope, InMemoryEventBus
from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.models import OutboxEvent
from ledger_core.testing import ADMIN, api_client, auth_header, fund_user, make_test_settings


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
    hub = EventHub(bus, public_prefixes=("round.",))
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


async def test_withdraw_and_transfer_via_api(api) -> None:
    client, _ = api
    await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 500},
                      headers={**ADMIN, "Idempotency-Key": "dep-a-0001"})
    await client.post("/v1/accounts", json={}, headers=auth_header("bob"))

    t = await client.post("/v1/transfers", json={"to_user_id": "bob", "amount": 200},
                          headers={**auth_header("alice"), "Idempotency-Key": "tr-000001"})
    assert t.status_code == 200 and t.json()["balance"] == 300

    too_much = await client.post("/v1/withdrawals", json={"amount": 301},
                                 headers={**auth_header("alice"), "Idempotency-Key": "wd-000001"})
    assert too_much.status_code == 422 and too_much.json()["error"]["code"] == "insufficient_funds"

    ok = await client.post("/v1/withdrawals", json={"amount": 300},
                           headers={**auth_header("alice"), "Idempotency-Key": "wd-000002"})
    assert ok.json()["balance"] == 0

    entries = (await client.get("/v1/accounts/me/entries", headers=auth_header("bob"))).json()
    assert [e["amount"] for e in entries] == [200]
    assert (await client.get("/v1/accounts/me", headers={"Authorization": "Bearer bob.forged"})).status_code == 401


async def test_points_currency_cannot_be_withdrawn_or_transferred(engine) -> None:
    settings = make_test_settings(non_cashable_currencies=["PTS"], non_transferable_currencies=["PTS"])
    async with api_client(settings=settings) as (client, _):
        await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 500, "currency": "PTS"},
                          headers={**ADMIN, "Idempotency-Key": "grant-0001"})
        await client.post("/v1/accounts", json={"currency": "PTS"}, headers=auth_header("bob"))
        wd = await client.post("/v1/withdrawals", json={"amount": 1, "currency": "PTS"},
                               headers={**auth_header("alice"), "Idempotency-Key": "wd-pts-01"})
        tr = await client.post("/v1/transfers", json={"to_user_id": "bob", "amount": 1, "currency": "PTS"},
                               headers={**auth_header("alice"), "Idempotency-Key": "tr-pts-01"})
        assert wd.status_code == 422 and tr.status_code == 422
        me = (await client.get("/v1/accounts/me?currency=PTS", headers=auth_header("alice"))).json()
        assert me["balance"] == 500
