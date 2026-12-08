"""Tenant isolation, enforced twice.

1. **ORM scoping (always on).** The current tenant lives in a ``ContextVar``. Every ORM
   SELECT/UPDATE/DELETE touching a :class:`TenantScoped` model gets ``tenant_id = :current``
   added automatically, and every INSERT gets ``tenant_id`` filled from the context. Service code
   never passes tenant ids around, and cannot forget them.
2. **PostgreSQL Row-Level Security (optional, recommended).** :func:`install_rls` adds a policy
   to every tenant-scoped table that compares ``tenant_id`` with the transaction-local setting
   ``app.tenant_id``. ``run_in_transaction`` sets that value, so even a raw SQL query or a bug that
   bypasses the ORM cannot read or write another tenant's rows. RLS only applies to a **non-superuser**
   DB role, so connect the app as a dedicated role in production.

``ALL_TENANTS`` ("*") is reserved for trusted background jobs (the outbox relay). Rows cannot be
inserted under it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import String, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column, with_loader_criteria

DEFAULT_TENANT = "default"
ALL_TENANTS = "*"
TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{1,30}[a-z0-9]$")

_current: ContextVar[str] = ContextVar("fle_tenant", default=DEFAULT_TENANT)


def current_tenant() -> str:
    return _current.get()


@contextmanager
def tenant_scope(tenant: str) -> Iterator[str]:
    token = _current.set(tenant)
    try:
        yield tenant
    finally:
        _current.reset(token)


def tenant_for_insert() -> str:
    tenant = current_tenant()
    if tenant == ALL_TENANTS:
        raise RuntimeError("refusing to insert tenant-scoped rows without a concrete tenant")
    return tenant


class TenantScoped:
    """Mixin: adds ``tenant_id`` and opts the model into automatic tenant filtering."""

    tenant_id: Mapped[str] = mapped_column(String(32), default=tenant_for_insert, index=True)


@event.listens_for(Session, "do_orm_execute")
def _apply_tenant_criteria(state: ORMExecuteState) -> None:
    tenant = current_tenant()
    if tenant == ALL_TENANTS:
        return
    if (state.is_select or state.is_update or state.is_delete) and not (
        state.is_column_load or state.is_relationship_load
    ):
        state.statement = state.statement.options(
            with_loader_criteria(TenantScoped, lambda cls: cls.tenant_id == tenant, include_aliases=True)
        )


async def set_db_tenant(session: object, tenant: str) -> None:
    """Set ``app.tenant_id`` for the current DB transaction (read by RLS policies)."""
    await session.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})  # type: ignore[attr-defined]


_POLICY = (
    "tenant_id = current_setting('app.tenant_id', true) "
    "OR current_setting('app.tenant_id', true) = '*'"
)


def install_rls(conn: Connection) -> list[str]:
    """Enable + force RLS with a tenant policy on every table that has a ``tenant_id`` column.

    Idempotent. Call with a sync connection, e.g. ``await conn.run_sync(install_rls)``.
    """
    from .db import Base

    tables = [t.name for t in Base.metadata.sorted_tables if "tenant_id" in t.c]
    for name in tables:
        conn.execute(text(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY'))
        conn.execute(text(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY'))
        conn.execute(text(f'DROP POLICY IF EXISTS tenant_isolation ON "{name}"'))
        conn.execute(text(f'CREATE POLICY tenant_isolation ON "{name}" USING ({_POLICY}) WITH CHECK ({_POLICY})'))
    return tables
