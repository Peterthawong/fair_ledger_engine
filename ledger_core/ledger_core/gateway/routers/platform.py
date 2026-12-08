"""Platform API: create and manage tenants (multi-tenant mode). Auth: ``X-Platform-Key``."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ledger_core.gateway.auth import require_platform
from ledger_core.gateway.tenants import hash_key, new_admin_key, new_token_secret
from ledger_core.ledger.models import Tenant
from ledger_core.ledger.tenancy import ALL_TENANTS, DEFAULT_TENANT, TENANT_SLUG_RE

router = APIRouter(prefix="/v1/platform", tags=["platform"], dependencies=[Depends(require_platform)])


class TenantIn(BaseModel):
    slug: str = Field(min_length=3, max_length=32, description="lowercase a-z, 0-9 and '-'")
    name: str = Field(min_length=1, max_length=200)


class TenantOut(BaseModel):
    slug: str
    name: str
    active: bool
    created_at: datetime


class TenantCredentials(TenantOut):
    admin_api_key: str = Field(description="shown once; store it securely")
    token_secret: str = Field(description="signs this tenant's user tokens; shown once")


class TenantPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    active: bool | None = None


def _out(t: Tenant) -> TenantOut:
    return TenantOut(slug=t.slug, name=t.name, active=t.active, created_at=t.created_at)


def _sm(request: Request):  # type: ignore[no-untyped-def]
    if not request.app.state.settings.multi_tenant:
        raise HTTPException(status.HTTP_409_CONFLICT, "enable FLE_MULTI_TENANT to manage tenants")
    return request.app.state.sessionmaker


@router.post("/tenants", response_model=TenantCredentials, status_code=201)
async def create_tenant(body: TenantIn, request: Request) -> TenantCredentials:
    if not TENANT_SLUG_RE.match(body.slug) or body.slug in (DEFAULT_TENANT, ALL_TENANTS):
        raise HTTPException(422, "invalid or reserved slug")
    key, secret = new_admin_key(), new_token_secret()
    tenant = Tenant(slug=body.slug, name=body.name, admin_key_hash=hash_key(key), token_secret=secret)
    try:
        async with _sm(request)() as s, s.begin():
            s.add(tenant)
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "tenant already exists") from None
    request.app.state.tenants.invalidate()
    return TenantCredentials(**_out(tenant).model_dump(), admin_api_key=key, token_secret=secret)


@router.get("/tenants", response_model=list[TenantOut])
async def list_tenants(request: Request) -> list[TenantOut]:
    async with _sm(request)() as s:
        return [_out(t) for t in (await s.execute(select(Tenant).order_by(Tenant.slug))).scalars().all()]


@router.patch("/tenants/{slug}", response_model=TenantOut)
async def update_tenant(slug: str, body: TenantPatch, request: Request) -> TenantOut:
    async with _sm(request)() as s, s.begin():
        tenant = await s.get(Tenant, slug, with_for_update=True)
        if tenant is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown tenant")
        for field, value in body.model_dump(exclude_unset=True).items():
            setattr(tenant, field, value)
    request.app.state.tenants.invalidate()
    return _out(tenant)


@router.post("/tenants/{slug}/rotate-keys", response_model=TenantCredentials)
async def rotate_keys(slug: str, request: Request, rotate_token_secret: bool = False) -> TenantCredentials:
    """New admin key (old one stops working). Rotating the token secret also logs out every user."""
    key = new_admin_key()
    async with _sm(request)() as s, s.begin():
        tenant = await s.get(Tenant, slug, with_for_update=True)
        if tenant is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown tenant")
        tenant.admin_key_hash = hash_key(key)
        if rotate_token_secret:
            tenant.token_secret = new_token_secret()
    request.app.state.tenants.invalidate()
    return TenantCredentials(**_out(tenant).model_dump(), admin_api_key=key, token_secret=tenant.token_secret)
