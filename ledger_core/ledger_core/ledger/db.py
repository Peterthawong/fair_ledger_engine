from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

log = logging.getLogger(__name__)

T = TypeVar("T")

# serialization_failure, deadlock_detected
RETRYABLE_SQLSTATES = frozenset({"40001", "40P01"})


class Base(DeclarativeBase):
    pass


def make_engine(url: str, *, pool_size: int = 20, max_overflow: int = 20) -> AsyncEngine:
    return create_async_engine(url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def _sqlstate(exc: DBAPIError) -> str | None:
    orig = exc.orig
    for candidate in (orig, getattr(orig, "__cause__", None)):
        if candidate is None:
            continue
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code:
            return str(code)
    return None


async def run_in_transaction(
    sessionmaker: async_sessionmaker[AsyncSession],
    fn: Callable[[AsyncSession], Awaitable[T]],
    *,
    retries: int = 3,
    tenant: str | None = None,
) -> T:
    """Run ``fn`` in one DB transaction; commit on success, roll back on error.

    The transaction runs for ``tenant`` (default: the tenant in the current context); both the ORM
    scoping and the RLS setting ``app.tenant_id`` are applied.
    Deadlocks / serialization failures are retried with backoff. Domain errors propagate
    unchanged (and the transaction is rolled back, so no partial ledger writes survive).
    """
    from .tenancy import current_tenant, set_db_tenant, tenant_scope

    with tenant_scope(tenant or current_tenant()) as scoped:
        return await _run(sessionmaker, fn, retries, scoped, set_db_tenant)


async def _run(sessionmaker, fn, retries, tenant, set_db_tenant):  # type: ignore[no-untyped-def]
    attempt = 0
    while True:
        async with sessionmaker() as session:
            try:
                async with session.begin():
                    await set_db_tenant(session, tenant)
                    return await fn(session)
            except DBAPIError as exc:
                if _sqlstate(exc) in RETRYABLE_SQLSTATES and attempt < retries:
                    attempt += 1
                    log.warning("retrying transaction after %s (attempt %d)", _sqlstate(exc), attempt)
                    await asyncio.sleep(0.01 * 2**attempt)
                    continue
                raise
