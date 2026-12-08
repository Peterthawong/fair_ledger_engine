from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import StatementError
from sqlalchemy.engine import make_url

from ledger_core.events.hub import EventHub
from ledger_core.events.publisher import InMemoryEventBus
from ledger_core.gateway.auth import issue_token, parse_token
from ledger_core.ledger.db import run_in_transaction
from ledger_core.ledger.models import Account, AccountKind, JournalTransaction
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts
from ledger_core.ledger.tenancy import ALL_TENANTS, install_rls, tenant_scope
from ledger_core.testing import ADMIN, TEST_DB_URL, api_client, auth_header, make_test_settings

PLATFORM = {"X-Platform-Key": "test-platform"}


async def _deposit(sm, tenant: str, user: str, amount: int, key: str):
    async def work(s):
        acct = await get_or_create_account(s, user, AccountKind.USER, "THB")
        sys = await system_accounts(s, "THB")
        return await post_transaction(
            s, idempotency_key=key, kind="deposit",
            postings=[Posting(sys.external.id, -amount), Posting(acct.id, amount)],
        )

    return await run_in_transaction(sm, work, tenant=tenant)


# ------------------------------------------------------------------ ORM scoping


async def test_same_user_and_key_are_independent_per_tenant(sm) -> None:
    a = await _deposit(sm, "acme", "alice", 100, "dep-1")
    b = await _deposit(sm, "globex", "alice", 700, "dep-1")  # same key, different tenant -> new tx
    assert a.created and b.created and a.transaction.id != b.transaction.id

    async def balances(s):
        return [(x.tenant_id, x.balance) for x in (await s.execute(select(Account).where(Account.owner_id == "alice"))).scalars()]

    assert await run_in_transaction(sm, balances, tenant="acme") == [("acme", 100)]
    assert await run_in_transaction(sm, balances, tenant="globex") == [("globex", 700)]
    assert sorted(await run_in_transaction(sm, balances, tenant=ALL_TENANTS)) == [("acme", 100), ("globex", 700)]

    rec_a = await run_in_transaction(sm, lambda s: reconcile(s, "THB"), tenant="acme")
    assert rec_a.ok and rec_a.trial_balance == 0

    # Replays are scoped too.
    again = await _deposit(sm, "acme", "alice", 100, "dep-1")
    assert not again.created and again.transaction.id == a.transaction.id


async def test_tenant_cannot_post_to_another_tenants_account(sm) -> None:
    await _deposit(sm, "acme", "alice", 100, "dep-1")
    acme_alice = await run_in_transaction(
        sm, lambda s: get_or_create_account(s, "alice", AccountKind.USER, "THB"), tenant="acme"
    )

    async def steal(s):
        sys = await system_accounts(s, "THB")
        return await post_transaction(
            s, idempotency_key="steal", kind="x",
            postings=[Posting(acme_alice.id, -50), Posting(sys.external.id, 50)],
        )

    from ledger_core.ledger.errors import NotFound

    with pytest.raises(NotFound):  # the row is invisible from globex, so it can't be locked or debited
        await run_in_transaction(sm, steal, tenant="globex")


async def test_inserting_without_a_concrete_tenant_is_refused(sm) -> None:
    with pytest.raises(StatementError, match="concrete tenant"):
        await run_in_transaction(
            sm, lambda s: get_or_create_account(s, "x", AccountKind.USER, "THB"), tenant=ALL_TENANTS
        )


# ------------------------------------------------------------------ PostgreSQL row-level security


async def test_row_level_security_blocks_raw_sql_across_tenants(engine, sm) -> None:
    await _deposit(sm, "acme", "alice", 100, "dep-1")
    await _deposit(sm, "globex", "bob", 200, "dep-1")
    async with engine.begin() as conn:
        tables = await conn.run_sync(install_rls)
        await conn.execute(text(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fle_app') "
            "THEN CREATE ROLE fle_app LOGIN PASSWORD 'fle_app'; END IF; END $$"
        ))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO fle_app"))
        await conn.execute(text("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO fle_app"))
        await conn.execute(text("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO fle_app"))
    assert {"accounts", "ledger_entries", "ledger_transactions", "outbox_events"} <= set(tables)

    url = make_url(TEST_DB_URL)
    conn = await asyncpg.connect(host=url.host, port=url.port or 5432, user="fle_app", password="fle_app",
                                 database=url.database)
    try:
        async def count(tenant: str | None) -> int:
            async with conn.transaction():
                if tenant is not None:
                    await conn.execute("SELECT set_config('app.tenant_id', $1, true)", tenant)
                return await conn.fetchval("SELECT count(*) FROM accounts WHERE owner_id IN ('alice', 'bob')")

        assert await count(None) == 0  # no tenant set -> sees nothing
        assert await count("acme") == 1
        assert await count("globex") == 1
        assert await count("*") == 2  # trusted relay mode

        with pytest.raises(asyncpg.PostgresError, match="row-level security"):
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.tenant_id', 'acme', true)")
                await conn.execute(
                    "INSERT INTO accounts (id, tenant_id, owner_id, kind, currency, balance, allow_negative)"
                    " VALUES ($1, 'globex', 'mallory', 'user', 'THB', 1000000, false)", uuid.uuid4()
                )
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', 'acme', true)")
            updated = await conn.execute("UPDATE accounts SET balance = balance + 1 WHERE owner_id = 'bob'")
        assert updated == "UPDATE 0"  # globex's row is invisible to acme
    finally:
        await conn.close()


# ------------------------------------------------------------------ tokens & hub


def test_token_format_and_tenant_binding() -> None:
    assert parse_token(issue_token("alice", "s")) == ("default", "alice", issue_token("alice", "s").split(".")[1])
    t = issue_token("alice", "secret-a", "acme")
    assert t.startswith("acme/alice.")
    forged = "globex/" + t.removeprefix("acme/")  # reuse acme's signature for globex
    tenant, user, sig = parse_token(forged)  # type: ignore[misc]
    assert tenant == "globex" and sig == t.split(".")[1]  # parses, but the signature won't verify (below)


async def test_hub_never_delivers_across_tenants() -> None:
    bus = InMemoryEventBus()
    hub = EventHub(bus, public_prefixes=("round.",))
    task = asyncio.create_task(hub.run())
    await hub.ready.wait()
    try:
        async with (
            hub.subscription(user_id=None, tenant_id="acme") as acme,
            hub.subscription(user_id="alice", tenant_id="globex") as globex_alice,
            hub.subscription(user_id=None, tenant_id="acme", admin=True) as acme_admin,
        ):
            await bus.publish("round.opened", {"event_id": "1", "tenant_id": "acme", "topic": "round.opened", "payload": {}})
            await bus.publish("bet.placed", {"event_id": "2", "tenant_id": "acme", "topic": "bet.placed",
                                             "payload": {"audience": ["alice"]}})
            await asyncio.sleep(0.05)

            def drain(sub):
                out = []
                while not sub.queue.empty():
                    out.append(sub.queue.get_nowait()["event_id"])
                return out

            assert drain(acme) == ["1"]
            assert drain(globex_alice) == []  # alice of globex is not alice of acme
            assert drain(acme_admin) == ["1", "2"]  # admin sees private events of its own tenant
    finally:
        task.cancel()


# ------------------------------------------------------------------ multi-tenant API


async def test_multi_tenant_api_end_to_end(engine) -> None:
    settings = make_test_settings(multi_tenant=True, platform_api_key="test-platform", tenant_cache_ttl=0)
    async with api_client(settings=settings) as (client, app):
        assert (await client.post("/v1/platform/tenants", json={"slug": "acme", "name": "Acme"})).status_code == 403
        creds = {}
        for slug in ("acme", "globex"):
            r = await client.post("/v1/platform/tenants", json={"slug": slug, "name": slug.title()}, headers=PLATFORM)
            assert r.status_code == 201, r.text
            creds[slug] = r.json()
        dup = await client.post("/v1/platform/tenants", json={"slug": "acme", "name": "x"}, headers=PLATFORM)
        assert dup.status_code == 409
        bad = await client.post("/v1/platform/tenants", json={"slug": "default", "name": "x"}, headers=PLATFORM)
        assert bad.status_code == 422

        adm = {s: {"X-Admin-Key": c["admin_api_key"]} for s, c in creds.items()}
        assert (await client.get("/v1/admin/whoami", headers=ADMIN)).status_code == 403  # no default tenant
        assert (await client.get("/v1/admin/whoami", headers=adm["acme"])).json()["tenant"] == "acme"

        dep = await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 500},
                                headers={**adm["acme"], "Idempotency-Key": "dep-alice-1"})
        assert dep.status_code == 200
        assert len((await client.get("/v1/admin/accounts?owner_id=alice", headers=adm["acme"])).json()) == 1
        assert (await client.get("/v1/admin/accounts?owner_id=alice", headers=adm["globex"])).json() == []

        acme_alice = issue_token("alice", creds["acme"]["token_secret"], "acme")
        me = await client.get("/v1/accounts/me", headers={"Authorization": f"Bearer {acme_alice}"})
        assert me.status_code == 200 and me.json()["balance"] == 500

        forged = "globex/" + acme_alice.removeprefix("acme/")
        assert (await client.get("/v1/accounts/me", headers={"Authorization": f"Bearer {forged}"})).status_code == 401
        globex_alice = issue_token("alice", creds["globex"]["token_secret"], "globex")
        assert (await client.get("/v1/accounts/me", headers={"Authorization": f"Bearer {globex_alice}"})).status_code == 404

        minted = (await client.post("/v1/admin/tokens", json={"user_id": "bob"}, headers=adm["acme"])).json()["token"]
        assert minted.startswith("acme/bob.")

        # Public reads need a tenant in multi-tenant mode.
        assert (await client.get("/v1/stream/sse")).status_code == 400

        # Key rotation and deactivation take effect immediately (cache TTL 0 here).
        rot = (await client.post("/v1/platform/tenants/acme/rotate-keys", headers=PLATFORM)).json()
        assert (await client.get("/v1/admin/whoami", headers=adm["acme"])).status_code == 403
        assert (await client.get("/v1/admin/whoami", headers={"X-Admin-Key": rot["admin_api_key"]})).status_code == 200
        await client.patch("/v1/platform/tenants/globex", json={"active": False}, headers=PLATFORM)
        assert (await client.get("/v1/admin/whoami", headers=adm["globex"])).status_code == 403
        assert (await client.get("/v1/accounts/me", headers={"Authorization": f"Bearer {globex_alice}"})).status_code == 401

        # Outbox events carry their tenant.
        await app.state.outbox.drain()
        tenants = {e.get("tenant_id") for e in app.state.bus.published}
        assert tenants == {"acme"}


async def test_single_tenant_mode_and_admin_console(api) -> None:
    client, _ = api
    assert (await client.get("/v1/platform/tenants", headers=PLATFORM)).status_code == 404  # platform API off
    page = await client.get("/admin")
    assert page.status_code == 200 and "Ledger admin" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]

    who = (await client.get("/v1/admin/whoami", headers=ADMIN)).json()
    assert who == {"tenant": "default", "modules": [], "default_currency": "THB", "multi_tenant": False}

    await client.post("/v1/admin/deposits", json={"user_id": "alice", "amount": 300},
                      headers={**ADMIN, "Idempotency-Key": "dep-alice-1"})
    accts = (await client.get("/v1/admin/accounts?owner_id=al&kind=user", headers=ADMIN)).json()
    assert [a["owner_id"] for a in accts] == ["alice"]
    entries = (await client.get(f"/v1/admin/accounts/{accts[0]['id']}/entries", headers=ADMIN)).json()
    assert [e["amount"] for e in entries] == [300]
    assert (await client.get(f"/v1/admin/accounts/{uuid.uuid4()}/entries", headers=ADMIN)).status_code == 404

    token = (await client.post("/v1/admin/tokens", json={"user_id": "alice"}, headers=ADMIN)).json()["token"]
    assert {"Authorization": f"Bearer {token}"} == auth_header("alice")


async def test_jt_rows_have_tenant(sm) -> None:
    await _deposit(sm, "acme", "alice", 1, "k-1")
    with tenant_scope(ALL_TENANTS):
        rows = await run_in_transaction(sm, lambda s: s.scalars(select(JournalTransaction.tenant_id)))
    assert set(rows) == {"acme"}
