"""Authentication: per-tenant admin keys, per-tenant signed user tokens, platform key.

User token: ``[<tenant>/]<user_id>.<sig>`` where ``sig = HMAC-SHA256(tenant_secret, "<tenant>/<user_id>")``
(the ``<tenant>/`` prefix is omitted for the ``default`` tenant). A tenant's backend mints tokens
with :func:`issue_token` and its token secret, or via ``POST /v1/admin/tokens``.

Swap :func:`resolve_token` for a JWT/OIDC validator if the buyer already has an identity provider;
routers only need ``request.state.tenant`` and a user id.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from ledger_core.ledger.tenancy import DEFAULT_TENANT, TENANT_SLUG_RE

from .tenants import TenantRegistry

USER_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _sign(tenant: str, user_id: str, secret: str) -> str:
    mac = hmac.new(secret.encode(), f"{tenant}/{user_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def issue_token(user_id: str, secret: str, tenant: str = DEFAULT_TENANT) -> str:
    if not USER_ID_RE.match(user_id):
        raise ValueError("invalid user id")
    prefix = "" if tenant == DEFAULT_TENANT else f"{tenant}/"
    return f"{prefix}{user_id}.{_sign(tenant, user_id, secret)}"


def parse_token(token: str) -> tuple[str, str, str] | None:
    body, sep, sig = token.rpartition(".")
    if not sep:
        return None
    tenant, slash, user_id = body.rpartition("/")
    tenant = tenant if slash else DEFAULT_TENANT
    if not USER_ID_RE.match(user_id) or (tenant != DEFAULT_TENANT and not TENANT_SLUG_RE.match(tenant)):
        return None
    return tenant, user_id, sig


def verify_token(token: str, secret: str, tenant: str = DEFAULT_TENANT) -> str | None:
    """Verify against a known secret (single-tenant helper)."""
    parsed = parse_token(token)
    if parsed is None or parsed[0] != tenant:
        return None
    _, user_id, sig = parsed
    return user_id if hmac.compare_digest(sig, _sign(tenant, user_id, secret)) else None


async def resolve_token(registry: TenantRegistry, token: str) -> tuple[str, str] | None:
    """Returns ``(tenant, user_id)`` for a valid token of an active tenant."""
    parsed = parse_token(token)
    if parsed is None:
        return None
    tenant, user_id, sig = parsed
    info = await registry.get(tenant)
    if info is None or not hmac.compare_digest(sig, _sign(tenant, user_id, info.token_secret)):
        return None
    return tenant, user_id


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token else None


def registry(request: Request) -> TenantRegistry:
    return request.app.state.tenants


async def optional_user(request: Request, authorization: Annotated[str | None, Header()] = None) -> str | None:
    token = _bearer(authorization)
    if token is None:
        return None
    resolved = await resolve_token(registry(request), token)
    if resolved is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    request.state.tenant, user = resolved
    return user


async def current_user(user: Annotated[str | None, Depends(optional_user)]) -> str:
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "missing bearer token", headers={"WWW-Authenticate": "Bearer"}
        )
    return user


async def require_admin(request: Request, x_admin_key: Annotated[str | None, Header()] = None) -> str:
    """Tenant admin. Returns the tenant slug, which every admin route is then scoped to."""
    info = await registry(request).by_admin_key(x_admin_key) if x_admin_key else None
    if info is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin key required")
    request.state.tenant = info.slug
    request.state.is_admin = True
    return info.slug


async def require_platform(request: Request, x_platform_key: Annotated[str | None, Header()] = None) -> None:
    expected = request.app.state.settings.platform_api_key
    if not expected:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "platform API is disabled")
    if not x_platform_key or not hmac.compare_digest(x_platform_key.encode(), expected.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "platform key required")


async def public_tenant(request: Request) -> str:
    """Tenant for unauthenticated reads: ``X-Tenant`` header or ``?tenant=`` (multi-tenant only)."""
    reg = registry(request)
    if not reg.multi:
        return DEFAULT_TENANT
    slug = request.headers.get("x-tenant") or request.query_params.get("tenant")
    if not slug:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Tenant header (or ?tenant=) is required")
    if await reg.get(slug) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown tenant")
    return slug


CurrentUser = Annotated[str, Depends(current_user)]
OptionalUser = Annotated[str | None, Depends(optional_user)]
AdminTenant = Annotated[str, Depends(require_admin)]
