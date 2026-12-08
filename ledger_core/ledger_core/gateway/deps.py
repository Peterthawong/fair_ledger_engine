from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Annotated, TypeVar

from fastapi import Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.config import Settings
from ledger_core.gateway.auth import public_tenant
from ledger_core.ledger.db import run_in_transaction

T = TypeVar("T")

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_\-:.]{8,128}$")
REPLAY_HEADER = "Idempotent-Replayed"


async def idempotency_key(
    key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str:
    if key is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key header is required")
    if not IDEMPOTENCY_KEY_RE.match(key):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key must be 8-128 chars of [A-Za-z0-9_-:.]")
    return key


IdempotencyKey = Annotated[str, Depends(idempotency_key)]


def mark_replay(response: Response, created: bool) -> None:
    response.headers[REPLAY_HEADER] = "false" if created else "true"


class Tx:
    """Per-request helper: ``await tx(lambda s: ...)`` runs in one retried DB transaction.

    The transaction is scoped to the request's tenant: the one proven by the admin key or user
    token (``request.state.tenant``), else the public ``X-Tenant`` (multi-tenant mode only).
    """

    def __init__(self, request: Request) -> None:
        self._request = request
        self._sm = request.app.state.sessionmaker

    async def tenant(self) -> str:
        tenant = getattr(self._request.state, "tenant", None)
        if tenant is None:
            tenant = await public_tenant(self._request)
            self._request.state.tenant = tenant
        return tenant

    async def __call__(self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        return await run_in_transaction(self._sm, fn, tenant=await self.tenant())


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


TxDep = Annotated[Tx, Depends(Tx)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
