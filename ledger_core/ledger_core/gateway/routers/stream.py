"""Realtime push: WebSocket and Server-Sent Events over the same hub.

* ``GET /v1/stream/sse?topics=round.,bet.`` with optional ``Authorization: Bearer``
* ``WS  /v1/stream/ws?token=...&topics=round.,bet.`` (browsers cannot set WS headers)

Anonymous clients receive public events only (topics registered by modules as public).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse

from ledger_core.events.hub import EventHub, parse_topics
from ledger_core.gateway.auth import OptionalUser, public_tenant, resolve_token
from ledger_core.ledger.tenancy import DEFAULT_TENANT

router = APIRouter(prefix="/v1/stream", tags=["stream"])


def sse_response(request: Request, *, tenant: str, user: str | None, topics: str | None, admin: bool = False):
    hub: EventHub = request.app.state.hub
    heartbeat = request.app.state.settings.sse_heartbeat_seconds

    async def events() -> AsyncIterator[str]:
        async with hub.subscription(tenant_id=tenant, user_id=user, topics=parse_topics(topics), admin=admin) as sub:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    return
                try:
                    env = await asyncio.wait_for(sub.next(), heartbeat)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if env is None:  # dropped as slow consumer
                    yield "event: overflow\ndata: {}\n\n"
                    return
                yield f"id: {env['event_id']}\nevent: {env['topic']}\ndata: {json.dumps(env, default=str)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sse")
async def sse(request: Request, user: OptionalUser, topics: Annotated[str | None, Query()] = None) -> StreamingResponse:
    tenant = getattr(request.state, "tenant", None) or await public_tenant(request)
    return sse_response(request, tenant=tenant, user=user, topics=topics)


@router.websocket("/ws")
async def ws(
    websocket: WebSocket,
    token: Annotated[str | None, Query()] = None,
    topics: Annotated[str | None, Query()] = None,
    tenant: Annotated[str | None, Query()] = None,
) -> None:
    registry = websocket.app.state.tenants
    user: str | None = None
    if token:
        resolved = await resolve_token(registry, token)
        if resolved is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        tenant, user = resolved
    elif not registry.multi:
        tenant = DEFAULT_TENANT
    elif not tenant or await registry.get(tenant) is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    assert tenant is not None
    hub: EventHub = websocket.app.state.hub
    await websocket.accept()

    async with hub.subscription(tenant_id=tenant, user_id=user, topics=parse_topics(topics)) as sub:

        async def pump() -> None:
            while (env := await sub.next()) is not None:
                await websocket.send_text(json.dumps(env, default=str))
            await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER)

        async def drain_client() -> None:
            # We do not expect client messages; this only detects disconnects.
            with contextlib.suppress(WebSocketDisconnect):
                while True:
                    await websocket.receive_text()

        tasks = {asyncio.create_task(pump()), asyncio.create_task(drain_client())}
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
