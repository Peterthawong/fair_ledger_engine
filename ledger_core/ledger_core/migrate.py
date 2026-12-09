"""Schema migrations for ledger_core and every installed module (Alembic).

Each package owns its tables, its migration history and its own Alembic version table, so a buyer
can install only the parts they bought. Packages announce themselves through the
``ledger_core.migrations`` entry-point group; ``ledger_core`` always runs first.

CLI (installed as ``fle-migrate``)::

    fle-migrate upgrade            # every installed component to head
    fle-migrate upgrade --rls      # ... then (re)install row-level-security policies
    fle-migrate current            # show each component's revision
    fle-migrate downgrade core base
    fle-migrate revision points -m "add market tags"   # autogenerate (for developers)

The database URL comes from ``FLE_DATABASE_URL`` (or ``--url``).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import sys
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

GROUP = "ledger_core.migrations"


@dataclass(frozen=True)
class Component:
    name: str
    package: str  # import path of the package holding ``migrations/``
    models: str  # module to import so the tables are registered on Base.metadata
    tables: frozenset[str]
    version_table: str
    order: int = 100
    depends_on: tuple[str, ...] = field(default=("core",))

    @property
    def script_location(self) -> str:
        pkg = importlib.import_module(self.package)
        return str(Path(pkg.__file__).parent / "migrations")  # type: ignore[arg-type]


CORE = Component(
    name="core",
    package="ledger_core",
    models="ledger_core.ledger.models",
    tables=frozenset({"accounts", "ledger_transactions", "ledger_entries", "outbox_events", "tenants"}),
    version_table="alembic_version_core",
    order=0,
    depends_on=(),
)


def discover() -> list[Component]:
    found: dict[str, Component] = {"core": CORE}
    for ep in entry_points(group=GROUP):
        comp = ep.load()
        if not isinstance(comp, Component):
            raise TypeError(f"entry point {ep.name!r} must point to a Component")
        found[comp.name] = comp
    comps = sorted(found.values(), key=lambda c: (c.order, c.name))
    names = {c.name for c in comps}
    for c in comps:
        missing = set(c.depends_on) - names
        if missing:
            raise RuntimeError(f"component {c.name!r} needs {sorted(missing)}")
    return comps


def _config(comp: Component, url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", comp.script_location)
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["component"] = comp
    return cfg


# ---------------------------------------------------------------- env.py support


def run_env(context: EnvironmentContext) -> None:
    """Called from every package's ``migrations/env.py``."""
    cfg = context.config
    comp: Component = cfg.attributes["component"]
    from ledger_core.ledger.db import Base

    for c in discover():  # register every model so cross-package foreign keys resolve
        importlib.import_module(c.models)

    def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
        if type_ == "table":
            return name in comp.tables
        table = getattr(obj, "table", None)
        return table is None or table.name in comp.tables

    def do_run(connection: Connection) -> None:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            version_table=comp.version_table,
            include_object=include_object,
            compare_type=True,
            render_as_batch=False,
        )
        with context.begin_transaction():
            context.run_migrations()

    url = cfg.get_main_option("sqlalchemy.url")
    existing = cfg.attributes.get("connection")
    if existing is not None:
        do_run(existing)
        return

    async def main() -> None:
        engine = create_async_engine(url, poolclass=pool.NullPool)
        async with engine.connect() as conn:
            await conn.run_sync(do_run)
            await conn.commit()
        await engine.dispose()

    asyncio.run(main())


# ---------------------------------------------------------------- programmatic API


def _with_connection(url: str, fn) -> None:  # type: ignore[no-untyped-def]
    """Run ``fn(sync_connection)`` in one transaction on a fresh async engine, then commit."""

    async def main() -> None:
        engine = create_async_engine(url, poolclass=pool.NullPool)
        async with engine.connect() as conn:
            await conn.run_sync(fn)
            await conn.commit()
        await engine.dispose()

    asyncio.run(main())


MIGRATION_LOCK_ID = 7_270_001  # pg advisory lock key shared by every fle-migrate run


def upgrade(url: str, target: str = "head", components: list[Component] | None = None, *, rls: bool = False) -> None:
    """Upgrade components in dependency order, in one transaction, under an advisory lock.

    Several app replicas may start at once: the lock makes them run one after another, and the
    later ones find nothing to do. If any component fails, nothing is applied.
    """
    comps = components or discover()

    def run(conn: Connection) -> None:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_ID})
        for comp in comps:
            cfg = _config(comp, url)
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, target)
        if rls:
            from ledger_core.ledger.tenancy import install_rls

            install_rls(conn)

    _with_connection(url, run)


def downgrade(url: str, component: str, target: str = "base") -> None:
    comps = {c.name: c for c in discover()}
    dependents = [c.name for c in comps.values() if component in c.depends_on]
    if target == "base" and dependents:
        raise SystemExit(f"downgrade {dependents} to base first: they depend on {component!r}")
    command.downgrade(_config(comps[component], url), target)


async def upgrade_async(url: str, components: list[Component] | None = None, *, rls: bool = False) -> None:
    """Same as :func:`upgrade`, callable from async code (tests, app startup)."""
    await asyncio.to_thread(upgrade, url, "head", components, rls=rls)


def main(argv: list[str] | None = None) -> None:
    import os

    parser = argparse.ArgumentParser(prog="fle-migrate", description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=os.environ.get("FLE_DATABASE_URL"))
    sub = parser.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("upgrade", help="upgrade every installed component")
    up.add_argument("target", nargs="?", default="head")
    up.add_argument("--rls", action="store_true", help="install row-level-security policies afterwards")
    down = sub.add_parser("downgrade", help="downgrade one component")
    down.add_argument("component")
    down.add_argument("target", nargs="?", default="-1")
    sub.add_parser("current", help="show each component's current revision")
    sub.add_parser("components", help="list installed components")
    rev = sub.add_parser("revision", help="autogenerate a new revision for one component")
    rev.add_argument("component")
    rev.add_argument("-m", "--message", required=True)
    args = parser.parse_args(argv)

    if args.cmd == "components":
        for c in discover():
            print(f"{c.name:10} {c.package:20} version_table={c.version_table} tables={sorted(c.tables)}")
        return
    if not args.url:
        parser.error("set FLE_DATABASE_URL or pass --url")
    if args.cmd == "upgrade":
        comps = discover()
        upgrade(args.url, args.target, comps, rls=args.rls)
        print(f"fle-migrate: {', '.join(c.name for c in comps)} at {args.target}" + (" (+RLS)" if args.rls else ""))
    elif args.cmd == "downgrade":
        downgrade(args.url, args.component, args.target)
    elif args.cmd == "current":
        for c in discover():
            print(f"[{c.name}]", flush=True)
            command.current(_config(c, args.url))
    elif args.cmd == "revision":
        comp = {c.name: c for c in discover()}[args.component]
        command.revision(_config(comp, args.url), message=args.message, autogenerate=True)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
