"""Fan-out hub: one bus subscription per process -> many WebSocket / SSE clients.

Routing: events whose payload has an ``audience`` list are private and go only to those users;
events without ``audience`` are delivered only if their topic starts with one of the hub's
``public_prefixes`` (modules register theirs, e.g. ``round.`` or ``market.``). ``audience`` is stripped before
delivery. Slow clients whose bounded queue overflows are disconnected rather than allowed to
block everyone else (they can reconnect and re-sync via REST).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from ledger_core.ledger.tenancy import DEFAULT_TENANT

from .publisher import Envelope, EventBus

log = logging.getLogger(__name__)

DEFAULT_TOPICS = ("",)  # empty prefix = every topic the subscriber is allowed to see


@dataclass(eq=False)
class Subscription:
    tenant_id: str
    user_id: str | None
    topics: tuple[str, ...]
    queue: asyncio.Queue[Envelope | None]
    public_prefixes: tuple[str, ...] = ()
    admin: bool = False  # sees every event of its tenant, including private ones
    overflowed: bool = field(default=False)

    def wants(self, env: Envelope) -> bool:
        topic = env.get("topic", "")
        if env.get("tenant_id", DEFAULT_TENANT) != self.tenant_id:
            return False  # never cross tenants
        if not any(topic.startswith(p) for p in self.topics):
            return False
        if self.admin:
            return True
        audience = (env.get("payload") or {}).get("audience")
        if audience is None:
            return any(topic.startswith(p) for p in self.public_prefixes)
        return self.user_id is not None and self.user_id in audience

    async def next(self) -> Envelope | None:
        """Next event, or ``None`` if the hub dropped this subscriber."""
        return await self.queue.get()


def _strip(env: Envelope) -> Envelope:
    payload = dict(env.get("payload") or {})
    payload.pop("audience", None)
    return {**env, "payload": payload}


class EventHub:
    def __init__(self, bus: EventBus, *, queue_size: int = 256, public_prefixes: Sequence[str] = ()) -> None:
        self._bus = bus
        self.public_prefixes = tuple(public_prefixes)
        self._queue_size = queue_size
        self._subs: set[Subscription] = set()
        self.ready = asyncio.Event()

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    async def run(self) -> None:
        stream = self._bus.subscribe()
        self.ready.set()
        async for env in stream:
            self.dispatch(env)

    def dispatch(self, env: Envelope) -> None:
        out: Envelope | None = None
        for sub in list(self._subs):
            if not sub.wants(env):
                continue
            out = out or _strip(env)
            try:
                sub.queue.put_nowait(out)
            except asyncio.QueueFull:
                log.info("dropping slow subscriber %s", sub.user_id)
                sub.overflowed = True
                self._subs.discard(sub)
                while not sub.queue.empty():
                    sub.queue.get_nowait()
                sub.queue.put_nowait(None)

    @asynccontextmanager
    async def subscription(
        self,
        *,
        user_id: str | None,
        topics: Sequence[str] = DEFAULT_TOPICS,
        tenant_id: str = DEFAULT_TENANT,
        admin: bool = False,
    ) -> AsyncIterator[Subscription]:
        sub = Subscription(
            tenant_id=tenant_id,
            admin=admin,
            user_id=user_id,
            topics=tuple(topics) or DEFAULT_TOPICS,
            queue=asyncio.Queue(self._queue_size),
            public_prefixes=self.public_prefixes,
        )
        self._subs.add(sub)
        try:
            yield sub
        finally:
            self._subs.discard(sub)


def parse_topics(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return DEFAULT_TOPICS
    topics = tuple(t.strip() for t in raw.split(",") if t.strip())
    return topics or DEFAULT_TOPICS
