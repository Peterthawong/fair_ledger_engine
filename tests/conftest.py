"""Test fixtures. DB tests need a real PostgreSQL (row locks / advisory locks / JSONB).

Default URL matches docker-compose; override with ``FLE_TEST_DATABASE_URL``.
The test database is created automatically if missing; tests are skipped if PG is unreachable.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.ledger import models  # noqa: F401
from app.ledger.db import Base, make_sessionmaker, run_in_transaction
from app.ledger.models import AccountKind
from app.ledger.service import Posting, get_or_create_account, post_transaction, system_accounts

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
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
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
        await conn.run_sync(Base.metadata.drop_all)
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
            idempotency_key=f"test-deposit:{user_id}:{amount}:{acct.balance}",
            kind="deposit",
            postings=[Posting(sys.external.id, -amount), Posting(acct.id, amount)],
        )
        return acct.id

    return await run_in_transaction(sm, work)


async def fund_house(sm: async_sessionmaker[AsyncSession], amount: int, currency: str = CURRENCY) -> None:
    async def work(s: AsyncSession) -> None:
        sys = await system_accounts(s, currency)
        await post_transaction(
            s,
            idempotency_key=f"test-house:{amount}:{sys.house.balance}",
            kind="house.fund",
            postings=[Posting(sys.external.id, -amount), Posting(sys.house.id, amount)],
        )

    await run_in_transaction(sm, work)


async def balance_of(sm: async_sessionmaker[AsyncSession], owner: str, kind: AccountKind = AccountKind.USER) -> int:
    async def work(s: AsyncSession) -> int:
        return (await get_or_create_account(s, owner, kind, CURRENCY)).balance

    return await run_in_transaction(sm, work)
