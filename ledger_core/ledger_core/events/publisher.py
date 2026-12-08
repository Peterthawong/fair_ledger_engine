"""Event bus used by the outbox worker (publish side) and the gateway hub (subscribe side).

Envelope shape: ``{"event_id", "sequence", "topic", "created_at", "payload"}``.
Delivery is at-least-once: consumers must de-duplicate by ``event_id``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Protocol

log = logging.getLogger(__name__)

Envelope = dict[str, Any]


class EventBus(Protocol):
    async def publish(self, topic: str, envelope: Envelope) -> None: ...

    def subscribe(self) -> AsyncIterator[Envelope]: ...

    async def close(self) -> None: ...


class InMemoryEventBus:
    """Single-process bus for dev and tests."""

    def __init__(self, queue_size: int = 10_000) -> None:
        self._queues: set[asyncio.Queue[Envelope]] = set()
        self._queue_size = queue_size
        self.published: list[Envelope] = []

    async def publish(self, topic: str, envelope: Envelope) -> None:
        self.published.append(envelope)
        for q in list(self._queues):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(envelope)

    def subscribe(self) -> AsyncIterator[Envelope]:
        # Register eagerly so nothing published after subscribe() returns is missed.
        q: asyncio.Queue[Envelope] = asyncio.Queue(self._queue_size)
        self._queues.add(q)

        async def stream() -> AsyncIterator[Envelope]:
            try:
                while True:
                    yield await q.get()
            finally:
                self._queues.discard(q)

        return stream()

    async def close(self) -> None:
        self._queues.clear()


class RedisEventBus:
    """Redis pub/sub fan-out so every gateway instance receives every event."""

    def __init__(self, url: str, prefix: str = "fle:") -> None:
        from redis.asyncio import Redis

        self._redis = Redis.from_url(url, decode_responses=True)
        self._prefix = prefix

    async def publish(self, topic: str, envelope: Envelope) -> None:
        await self._redis.publish(self._prefix + topic, json.dumps(envelope, default=str))

    async def subscribe(self) -> AsyncIterator[Envelope]:
        while True:
            pubsub = self._redis.pubsub(ignore_subscribe_messages=True)
            try:
                await pubsub.psubscribe(self._prefix + "*")
                async for msg in pubsub.listen():
                    if msg.get("type") != "pmessage":
                        continue
                    try:
                        yield json.loads(msg["data"])
                    except (TypeError, ValueError):
                        log.warning("dropping malformed event on %s", msg.get("channel"))
            except asyncio.CancelledError:
                raise
            except Exception:  # connection lost -> resubscribe
                log.exception("redis subscription failed; reconnecting")
                await asyncio.sleep(1.0)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.aclose()

    async def close(self) -> None:
        await self._redis.aclose()
