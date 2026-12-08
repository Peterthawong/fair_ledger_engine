"""Application assembly.

Run:  uvicorn app.main:app --reload
      (or ``uvicorn app.main:create_app --factory``)

Lifecycle: DB engine -> (optional) schema -> event bus -> hub listener + outbox worker.
On shutdown the worker gets a stop signal, the hub is cancelled, then bus and DB are closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings
from app.engine.outbox import OutboxWorker
from app.engine.publisher import EventBus, InMemoryEventBus, RedisEventBus
from app.engine.service import EngineConfig, GameEngine
from app.gateway.errors import register_error_handlers
from app.gateway.hub import EventHub
from app.gateway.routers import accounts, admin, rounds, stream
from app.ledger import models  # noqa: F401 - register tables on Base.metadata
from app.ledger.db import Base, make_engine, make_sessionmaker

log = logging.getLogger("fair_ledger_engine")


def create_app(settings: Settings | None = None, *, bus: EventBus | None = None) -> FastAPI:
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
        hub = EventHub(event_bus, queue_size=settings.stream_queue_size)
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

        app.state.settings = settings
        app.state.db = db
        app.state.sessionmaker = sm
        app.state.bus = event_bus
        app.state.hub = hub
        app.state.outbox = worker
        app.state.engine = GameEngine(
            EngineConfig(house_edge_bp=settings.house_edge_bp, min_stake=settings.min_stake, max_stake=settings.max_stake)
        )
        log.info("fair ledger engine started")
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
            log.info("fair ledger engine stopped")

    app = FastAPI(title="Fair Ledger Engine", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    register_error_handlers(app)
    for r in (accounts.router, admin.router, rounds.router, stream.router):
        app.include_router(r)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, object]:
        hub: EventHub | None = getattr(app.state, "hub", None)
        return {"status": "ok", "subscribers": hub.subscriber_count if hub else 0}

    return app


app = create_app()
