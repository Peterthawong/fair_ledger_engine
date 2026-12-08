"""Application assembly with pluggable modules.

    from ledger_core.app import create_app
    app = create_app()                                   # wallet / ledger only
    app = create_app(modules=[points_predict.module()])  # + a product module

Run: ``uvicorn ledger_core.app:app`` (core only).

Lifecycle: DB engine -> (optional) schema -> event bus -> hub listener + outbox worker.
On shutdown the worker gets a stop signal, the hub is cancelled, then bus and DB are closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import APIRouter, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.config import Settings
from ledger_core.events.hub import EventHub
from ledger_core.events.outbox import OutboxWorker
from ledger_core.events.publisher import EventBus, InMemoryEventBus, RedisEventBus
from ledger_core.gateway.errors import register_error_handlers
from ledger_core.gateway.routers import accounts, admin, stream
from ledger_core.ledger import models  # noqa: F401 - register tables on Base.metadata
from ledger_core.ledger.db import Base, make_engine, make_sessionmaker

log = logging.getLogger("ledger_core")

# (session, user_id, amount, currency) -> None; raise a DomainError to reject the deposit
DepositGuard = Callable[[AsyncSession, str, int, str], Awaitable[None]]


@dataclass
class Module:
    """A product module plugged into the core app.

    ``setup`` runs during startup (after DB/bus are ready) and typically stores the module's
    service object on ``app.state``. Models must be declared on ``ledger_core.ledger.db.Base``
    and imported before ``create_app`` so ``create_all`` sees them.
    """

    name: str
    routers: Sequence[APIRouter] = ()
    public_topic_prefixes: Sequence[str] = ()
    deposit_guards: Sequence[DepositGuard] = ()
    setup: Callable[[FastAPI], None] | None = None


def create_app(
    settings: Settings | None = None,
    *,
    bus: EventBus | None = None,
    modules: Sequence[Module] = (),
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = make_engine(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)
        if settings.auto_create_schema:
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        sm = make_sessionmaker(db)

        event_bus: EventBus = bus or (
            RedisEventBus(settings.redis_url, settings.redis_channel_prefix) if settings.redis_url else InMemoryEventBus()
        )
        hub = EventHub(
            event_bus,
            queue_size=settings.stream_queue_size,
            public_prefixes=[p for m in modules for p in m.public_topic_prefixes],
        )
        worker = OutboxWorker(
            sm,
            event_bus,
            batch_size=settings.outbox_batch_size,
            poll_interval=settings.outbox_poll_interval,
            max_attempts=settings.outbox_max_attempts,
        )
        stop = asyncio.Event()
        hub_task = asyncio.create_task(hub.run(), name="event-hub")
        worker_task = asyncio.create_task(worker.run(stop), name="outbox-worker")
        await asyncio.wait_for(hub.ready.wait(), 5)

        app.state.db = db
        app.state.sessionmaker = sm
        app.state.bus = event_bus
        app.state.hub = hub
        app.state.outbox = worker
        for m in modules:
            if m.setup:
                m.setup(app)
        log.info("started with modules: %s", [m.name for m in modules] or "none")
        try:
            yield
        finally:
            stop.set()
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(worker_task, 5)
            hub_task.cancel()
            await asyncio.gather(hub_task, return_exceptions=True)
            await event_bus.close()
            await db.dispose()

    app = FastAPI(title=settings.app_title, version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.modules = [m.name for m in modules]
    app.state.deposit_guards = [g for m in modules for g in m.deposit_guards]
    register_error_handlers(app)
    for r in (accounts.router, admin.router, stream.router):
        app.include_router(r)
    for m in modules:
        for r in m.routers:
            app.include_router(r)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, object]:
        hub: EventHub | None = getattr(app.state, "hub", None)
        return {"status": "ok", "modules": app.state.modules, "subscribers": hub.subscriber_count if hub else 0}

    return app


def __getattr__(name: str) -> object:  # lazy ``app`` so importing this module has no side effects
    if name == "app":
        return create_app()
    raise AttributeError(name)
