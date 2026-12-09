"""Pytest fixtures and helpers shared by ledger_core and every module built on it.

Usage in a module's ``tests/conftest.py``::

    from ledger_core.testing import *  # noqa: F403  (engine, sm fixtures + helpers)

DB tests need a real PostgreSQL (row locks / advisory locks / JSONB). The default URL matches
docker-compose; override with ``FLE_TEST_DATABASE_URL``. The test database is created if
missing; tests are skipped if PostgreSQL is unreachable. Each test starts from an empty schema.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from ledger_core.ledger import models  # noqa: F401
from ledger_core.ledger.db import Base, make_sessionmaker, run_in_transaction
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, system_accounts

__all__ = [
    "TEST_DB_URL",
    "CURRENCY",
    "engine",
    "sm",
    "fund_user",
    "fund_operator",
    "balance_of",
]

TEST_DB_URL = os.environ.get(
    "FLE_TEST_DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/fair_ledger_test"
)
CURRENCY = "THB"

_db_ready: bool | None = None


async def _ensure_database() -> bool:
    global _db_ready
    if _db_ready is not None:
        return _db_ready
    url = make_url(TEST_DB_URL)
    try:
        conn = await asyncpg.connect(
            host=url.host, port=url.port or 5432, user=url.username, password=url.password, database="postgres",
            timeout=3,
        )
    except (OSError, asyncpg.PostgresError, TimeoutError):
        _db_ready = False
        return False
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database):
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()
    _db_ready = True
    return True


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    if not await _ensure_database():
        pytest.skip("PostgreSQL not available (set FLE_TEST_DATABASE_URL or run docker compose up)")
    eng = create_async_engine(TEST_DB_URL, pool_size=60, max_overflow=20)
    async with eng.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture
def sm(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(engine)


async def fund_user(sm: async_sessionmaker[AsyncSession], user_id: str, amount: int, currency: str = CURRENCY):
    async def work(s: AsyncSession):
        acct = await get_or_create_account(s, user_id, AccountKind.USER, currency)
        sys = await system_accounts(s, currency)
        await post_transaction(
            s,
            idempotency_key=f"test-deposit:{user_id}:{currency}:{amount}:{acct.balance}",
            kind="deposit",
            postings=[Posting(sys.external.id, -amount), Posting(acct.id, amount)],
        )
        return acct.id

    return await run_in_transaction(sm, work)


async def fund_operator(sm: async_sessionmaker[AsyncSession], amount: int, currency: str = CURRENCY) -> None:
    async def work(s: AsyncSession) -> None:
        sys = await system_accounts(s, currency)
        await post_transaction(
            s,
            idempotency_key=f"test-operator:{currency}:{amount}:{sys.operator.balance}",
            kind="operator.fund",
            postings=[Posting(sys.external.id, -amount), Posting(sys.operator.id, amount)],
        )

    await run_in_transaction(sm, work)


async def balance_of(
    sm: async_sessionmaker[AsyncSession], owner: str, kind: str = AccountKind.USER, currency: str = CURRENCY
) -> int:
    async def work(s: AsyncSession) -> int:
        return (await get_or_create_account(s, owner, kind, currency)).balance

    return await run_in_transaction(sm, work)


# ------------------------------------------------------------------ API helpers

TEST_TOKEN_SECRET = "test-secret"
TEST_ADMIN_KEY = "test-admin"
ADMIN = {"X-Admin-Key": TEST_ADMIN_KEY}


def make_test_settings(**overrides: object):
    from ledger_core.config import Settings

    values: dict[str, object] = {
        "database_url": TEST_DB_URL,
        "auto_create_schema": False,
        "redis_url": None,
        "token_secret": TEST_TOKEN_SECRET,
        "admin_api_key": TEST_ADMIN_KEY,
        "outbox_poll_interval": 0.02,
        "default_currency": CURRENCY,
    }
    values.update(overrides)
    return Settings(**values)


def auth_header(user: str) -> dict[str, str]:
    from ledger_core.gateway.auth import issue_token

    return {"Authorization": f"Bearer {issue_token(user, TEST_TOKEN_SECRET)}"}


@asynccontextmanager
async def api_client(modules=(), settings=None):
    """Start the app (lifespan included) with an in-memory bus; yields ``(client, app)``."""
    import httpx

    from ledger_core.app import create_app
    from ledger_core.events.publisher import InMemoryEventBus

    app = create_app(settings or make_test_settings(), bus=InMemoryEventBus(), modules=modules)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client, app


async def next_event(sub, topic: str, timeout: float = 3.0):
    """Wait for the next hub event with ``topic`` on a subscription."""
    import asyncio

    async def wait():
        while True:
            env = await sub.next()
            if env and env["topic"] == topic:
                return env

    return await asyncio.wait_for(wait(), timeout)


__all__ += ["ADMIN", "TEST_TOKEN_SECRET", "make_test_settings", "auth_header", "api_client", "next_event"]


# ------------------------------------------------------------------ migrations


async def assert_migrations_in_sync(component_names: list[str]) -> None:
    """Fresh DB -> upgrade -> no diff vs models -> downgrade to base -> upgrade again.

    Call from a test that does *not* use the ``engine`` fixture (it needs an empty schema).
    """
    import asyncio

    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect as sa_inspect

    from ledger_core import migrate

    if not await _ensure_database():
        pytest.skip("PostgreSQL not available")
    comps = [c for c in migrate.discover() if c.name in component_names]
    assert [c.name for c in comps] == sorted(component_names, key=lambda n: [c.name for c in migrate.discover()].index(n))
    tables = set().union(*(c.tables for c in comps))

    eng = create_async_engine(TEST_DB_URL)
    async with eng.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))

    await migrate.upgrade_async(TEST_DB_URL, comps)

    def diff(sync_conn):  # type: ignore[no-untyped-def]
        def include(obj, name, type_, reflected, compare_to):  # type: ignore[no-untyped-def]
            if type_ == "table":
                return name in tables
            t = getattr(obj, "table", None)
            return t is None or t.name in tables

        ctx = MigrationContext.configure(sync_conn, opts={"include_object": include, "compare_type": True})
        return compare_metadata(ctx, Base.metadata)

    async with eng.connect() as conn:
        diffs = await conn.run_sync(diff)
    assert diffs == [], f"models and migrations differ: {diffs}"

    import alembic.command

    for comp in reversed(comps):  # dependents first, core last
        await asyncio.to_thread(alembic.command.downgrade, migrate._config(comp, TEST_DB_URL), "base")
    async with eng.connect() as conn:
        left = await conn.run_sync(lambda c: set(sa_inspect(c).get_table_names()) & tables)
    assert left == set(), f"tables left after downgrade: {left}"

    await migrate.upgrade_async(TEST_DB_URL, comps)  # the cycle must be repeatable
    await eng.dispose()


__all__ += ["assert_migrations_in_sync"]
