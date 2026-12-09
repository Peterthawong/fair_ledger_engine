# Changelog

## 0.3.0

* **Migrations.**
  * Alembic histories per package, each with its own version table.
  * `fle-migrate` CLI (`upgrade`, `--rls`, `current`, `downgrade`, `revision`, `components`), running in one transaction under an advisory lock so it is safe with many replicas.
  * Migration-drift test helper (`ledger_core.testing.assert_migrations_in_sync`).
* **Docker.**
  * Multi-stage image choosing the installed packages through the `PACKAGES` build arg. Runs as a non-root user, has a health check, and migrates on start.
  * `docker compose --profile app` runs the full stack.
* **CI.** GitHub Actions runs every test suite on PostgreSQL, builds the image and smoke-tests it.
* **Docs.** `INSTALL.md` (local, Docker, production checklist, multi-tenant setup, troubleshooting) and product listing copy in `docs/listings/`.

## 0.2.0

* Multi-tenancy: ORM scoping plus optional PostgreSQL row-level security, per-tenant keys and tokens, and a platform API.
* Admin console at `/admin`.
* Split into `ledger_core`, `points_predict` and `licensed_gaming`.

## 0.1.0

* Initial double-entry ledger, commit-reveal dice engine, transactional outbox and realtime gateway.
