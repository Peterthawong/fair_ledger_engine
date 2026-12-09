# Listing: Ledger Core

> Copy for Polar / Gumroad / your own site. Replace everything in `[brackets]`.

## Title

**Ledger Core: a production-grade wallet & points ledger for FastAPI + PostgreSQL**

## Tagline (one line)

Double-entry balances that never go negative, never post twice, and never leak between customers. Drop it into any Python backend.

## Description

Every app that holds balances eventually hits the same bugs:

* a double-click that charges twice
* two requests that overdraw a wallet at the same moment
* a "quick fix" that leaves the books out of balance

Ledger Core solves this once, with tested code you own.

It is a **double-entry ledger** service built on FastAPI, SQLAlchemy 2 and PostgreSQL. Use it for:

* loyalty points
* in-app credits
* game currency
* marketplace escrow
* tips
* any balance your users care about

## What you get

* **Money that adds up.** Every transaction balances to zero, enforced in code and re-checked by a built-in reconciliation endpoint.
* **No double-spends.**
  * Row locking in a fixed order, so concurrent requests cannot deadlock.
  * A database `CHECK` constraint as a last line of defence.
  * Tested with 50 simultaneous withdrawals against one wallet.
* **Exactly-once API.** Every write takes an `Idempotency-Key`. Retries return the original result. Reusing a key with a different body is rejected.
* **Multi-tenant out of the box.**
  * One deployment serves many clients.
  * Isolation is enforced twice: automatic ORM scoping, plus optional **PostgreSQL row-level security**, tested with a non-superuser role.
  * A platform API creates tenants and rotates keys.
* **Realtime.** WebSocket and Server-Sent Events, fed by a **transactional outbox**, so an event is only sent for a change that really committed. Uses Redis for multiple instances.
* **Admin console.**
  * A single page at `/admin`: balances, reconciliation, account search and history, deposits, token minting and a live event feed.
  * No build step.
* **Migrations that are safe to run.** `fle-migrate` runs Alembic under an advisory lock in one transaction, so replicas can start together.
* **Extensible.** Build your own module (orders, subscriptions, rewards) with the same building blocks:
  * `post_transaction`
  * the `StateMachine` helper
  * the `TenantScoped` mixin
  * shared test fixtures
* **Ships ready to run.** Dockerfile, docker-compose, GitHub Actions CI, and an install and production guide.

## Tested

[25] automated tests run against a real PostgreSQL, including concurrency, idempotency, tenant isolation (ORM and RLS), outbox retry and a migration-drift check.

## Requirements

Python 3.11+, PostgreSQL 14+ (16 recommended), Redis (for more than one instance).

## Licence options (suggested structure, set your own prices)

| Tier | For | Includes |
|---|---|---|
| **Solo** `[$___]` | One developer, one product | Source code, 6 months of updates |
| **Team** `[$___]` | One company, unlimited internal products | Source code, 12 months of updates, priority email |
| **Agency** `[$___]` | Use in client projects | Everything in Team, plus a right to deliver inside client work (no resale as a template) |

## FAQ

**Is it a SaaS?** No. You get the full source and run it on your own infrastructure.

**Can I use it for real money?** It is accounting infrastructure. Holding customer funds is regulated in most countries, so check what licences your product needs.

**What about refunds / chargebacks?** Model them as ordinary balanced transactions. The ledger never edits history.

**Do I need multi-tenancy?** No. Single-tenant is the default and needs no setup.

[Refund policy] · [Support email] · [Link to demo or screenshots]
