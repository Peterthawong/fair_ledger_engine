"""Tenant lookup for the gateway (admin keys, token secrets), with a short in-memory cache.

Single-tenant mode (``FLE_MULTI_TENANT=false``, the default): there is one tenant, ``default``,
whose admin key and token secret come from settings. No ``tenants`` rows are needed.

Multi-tenant mode: tenants live in the ``tenants`` table and are managed through the platform
API. Lookups are cached for ``cache_ttl`` seconds, so a rotated or deactivated key stops
working on every instance within that window.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger_core.config import Settings
from ledger_core.ledger.models import Tenant
from ledger_core.ledger.tenancy import DEFAULT_TENANT


@dataclass(frozen=True)
class TenantInfo:
    slug: str
    token_secret: str
    active: bool = True


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_admin_key() -> str:
    return "fle_adm_" + secrets.token_urlsafe(32)


def new_token_secret() -> str:
    return secrets.token_urlsafe(48)


class TenantRegistry:
    def __init__(
        self, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession] | None, *, cache_ttl: float = 10.0
    ) -> None:
        self.settings = settings
        self._sm = sessionmaker
        self.cache_ttl = cache_ttl
        self._by_slug: dict[str, TenantInfo] = {}
        self._by_key_hash: dict[str, TenantInfo] = {}
        self._loaded_at = 0.0

    @property
    def multi(self) -> bool:
        return self.settings.multi_tenant

    async def reload(self) -> None:
        assert self._sm is not None
        async with self._sm() as s:
            rows = (await s.execute(select(Tenant))).scalars().all()
        self._by_slug = {t.slug: TenantInfo(t.slug, t.token_secret, t.active) for t in rows}
        self._by_key_hash = {t.admin_key_hash: self._by_slug[t.slug] for t in rows}
        self._loaded_at = time.monotonic()

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    async def _fresh(self) -> None:
        if time.monotonic() - self._loaded_at > self.cache_ttl:
            await self.reload()

    async def get(self, slug: str) -> TenantInfo | None:
        if not self.multi:
            return TenantInfo(DEFAULT_TENANT, self.settings.token_secret) if slug == DEFAULT_TENANT else None
        await self._fresh()
        info = self._by_slug.get(slug)
        return info if info and info.active else None

    async def by_admin_key(self, key: str) -> TenantInfo | None:
        if not self.multi:
            ok = hmac.compare_digest(key.encode(), self.settings.admin_api_key.encode())
            return TenantInfo(DEFAULT_TENANT, self.settings.token_secret) if ok else None
        await self._fresh()
        info = self._by_key_hash.get(hash_key(key))
        return info if info and info.active else None
