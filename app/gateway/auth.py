"""Minimal HMAC bearer tokens (``<user_id>.<signature>``) + admin API key.

Swap ``verify_token`` for a JWT/OIDC validator in production; routers only depend on
``current_user`` returning a user id string.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

USER_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _sign(user_id: str, secret: str) -> str:
    mac = hmac.new(secret.encode(), user_id.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def issue_token(user_id: str, secret: str) -> str:
    if not USER_ID_RE.match(user_id):
        raise ValueError("invalid user id")
    return f"{user_id}.{_sign(user_id, secret)}"


def verify_token(token: str, secret: str) -> str | None:
    user_id, sep, sig = token.rpartition(".")
    if not sep or not USER_ID_RE.match(user_id):
        return None
    return user_id if hmac.compare_digest(sig, _sign(user_id, secret)) else None


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token else None


async def optional_user(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> str | None:
    token = _bearer(authorization)
    if token is None:
        return None
    user = verify_token(token, request.app.state.settings.token_secret)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    return user


async def current_user(user: Annotated[str | None, Depends(optional_user)]) -> str:
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "missing bearer token", headers={"WWW-Authenticate": "Bearer"}
        )
    return user


async def require_admin(request: Request, x_admin_key: Annotated[str | None, Header()] = None) -> None:
    expected = request.app.state.settings.admin_api_key
    if not x_admin_key or not hmac.compare_digest(x_admin_key, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin key required")


CurrentUser = Annotated[str, Depends(current_user)]
OptionalUser = Annotated[str | None, Depends(optional_user)]
