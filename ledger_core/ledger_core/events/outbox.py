"""Transactional outbox relay: DB -> event bus, at-least-once.

Rows are claimed with ``FOR UPDATE SKIP LOCKED`` so several workers can run in parallel without
publishing the same row concurrently. A row is marked published only after the bus accepted it;
if the process dies in between, the row is re-published (consumers dedupe by ``event_id``).
On a publish error the batch stops (to keep order) and the row's ``attempts`` is incremented;
after ``max_attempts`` the row is parked (dead-lettered) and left for an operator.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger_core.ledger.models import OutboxEvent
from ledger_core.ledger.tenancy import ALL_TENANTS, set_db_tenant, tenant_scope

from .publisher import Envelope, EventBus

log = logging.getLogger(__name__)


def to_envelope(ev: OutboxEvent) -> Envelope:
    return {
        "event_id": str(ev.event_id),
        "tenant_id": ev.tenant_id,
        "sequence": ev.id,
        "topic": ev.topic,
        "created_at": ev.created_at.isoformat() if ev.created_at else None,
        "payload": ev.payload,
    }


class OutboxWorker:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        bus: EventBus,
        *,
        batch_size: int = 100,
        poll_interval: float = 0.2,
        max_attempts: int = 20,
    ) -> None:
        self._sm = sessionmaker
        self._bus = bus
        self.batch_size = batch_size
        self.poll_interval = poll_interval
        self.max_attempts = max_attempts

    async def run_once(self) -> int:
        """Publish one batch (all tenants). Returns the number of events published."""
        with tenant_scope(ALL_TENANTS):
            return await self._run_once()

    async def _run_once(self) -> int:
        async with self._sm() as session, session.begin():
            await set_db_tenant(session, ALL_TENANTS)
            rows = (
                await session.execute(
                    select(OutboxEvent)
                    .where(OutboxEvent.published_at.is_(None), OutboxEvent.attempts < self.max_attempts)
                    .order_by(OutboxEvent.id)
                    .limit(self.batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            published = 0
            for ev in rows:
                try:
                    await self._bus.publish(ev.topic, to_envelope(ev))
                except Exception as exc:  # noqa: BLE001 - any bus failure is retried later
                    ev.attempts += 1
                    ev.last_error = repr(exc)[:1000]
                    log.warning("outbox publish failed for event %s (attempt %d): %r", ev.id, ev.attempts, exc)
                    break
                ev.published_at = datetime.now(UTC)
                published += 1
            return published

    async def drain(self) -> int:
        """Publish until nothing is left (useful in tests / shutdown)."""
        total = 0
        while n := await self.run_once():
            total += n
        return total

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                n = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox worker iteration failed")
                n = 0
            if n == 0 or n < self.batch_size:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.poll_interval)
