# ledger-core (part 1)

A double-entry wallet and points ledger on FastAPI, PostgreSQL and Redis. Use it for anything that moves balances: loyalty points, in-game currency, marketplace escrow, tips or credits.

```
ledger_core/
├── ledger/     # models, post_transaction, locking, reconciliation, StateMachine, tenancy (+ RLS)
├── events/     # transactional outbox worker, Redis / in-memory bus, WebSocket/SSE hub
├── gateway/    # FastAPI routers, tenant/admin/user auth, Idempotency-Key, admin console (static/)
├── app.py      # create_app(modules=[...]) + lifecycle
├── migrate.py  # fle-migrate CLI: per-package Alembic histories, advisory-locked upgrade
├── migrations/ # core Alembic history
└── testing.py  # pytest fixtures/helpers for modules built on the core
```

## Guarantees

| Guarantee | Mechanism |
|---|---|
| Every transaction balances | ≥2 postings, non-zero, one currency, sum = 0; `reconcile()` re-checks from entries |
| Wallets never overdraw | Check under row lock + DB `CHECK (allow_negative OR balance >= 0)` |
| No deadlocks | Accounts locked `FOR UPDATE` in ascending id order; deadlock/serialization errors retried |
| Exactly-once | Unique idempotency key per journal transaction + advisory lock on the key; same key with a different body → 409 |
| Events match state | Outbox row written in the same DB transaction; relayed at-least-once with `SKIP LOCKED`; dedupe by `event_id` |

## Multi-tenancy

One deployment can serve many clients. Every row of every tenant-scoped table (core and modules) carries `tenant_id`, and isolation is enforced twice:

1. **ORM scoping (always on).** The request's tenant is held in a context variable. Every ORM query on a `TenantScoped` model gets `tenant_id = :tenant` added automatically, and every insert is stamped with it. Service code never handles tenant ids, so it can't forget one. Unique keys (account identity, idempotency keys) are per tenant.
2. **PostgreSQL row-level security (opt-in, `FLE_ENABLE_RLS=true`).** Each transaction sets `app.tenant_id`, and a policy on every tenant table compares against it. A raw SQL query or a bug that bypasses the ORM still can't read or write another tenant's rows. RLS does **not** apply to superusers, so run the app as a dedicated role:

```sql
CREATE ROLE fle_app LOGIN PASSWORD '...';
GRANT USAGE ON SCHEMA public TO fle_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO fle_app;   -- no DELETE: the ledger is append-only
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO fle_app;
```

Create the schema and policies as the owner with `fle-migrate upgrade --rls`, then run the app as `fle_app` with `FLE_AUTO_CREATE_SCHEMA=false` and `FLE_MIGRATE_ON_START=false`. `INSTALL.md` §5 has the full grant script.

| Mode | How tenants are identified |
|---|---|
| Single-tenant (default) | One tenant, `default`. `FLE_ADMIN_API_KEY` / `FLE_TOKEN_SECRET` from settings, as before |
| Multi-tenant (`FLE_MULTI_TENANT=true` + `FLE_PLATFORM_API_KEY`) | Admin key → its tenant. User token `acme/alice.<sig>`, signed with the tenant's own secret. Public reads send `X-Tenant: acme` (or `?tenant=` for SSE/WS) |

The platform API (`X-Platform-Key`) manages tenants:

| Method | Path | |
|---|---|---|
| POST | `/v1/platform/tenants` `{slug, name}` | Returns the admin key and token secret **once** |
| GET | `/v1/platform/tenants` | |
| PATCH | `/v1/platform/tenants/{slug}` `{name?, active?}` | Deactivating blocks its keys and tokens |
| POST | `/v1/platform/tenants/{slug}/rotate-keys?rotate_token_secret=` | Old admin key stops working |

Keys are cached for `FLE_TENANT_CACHE_TTL` seconds (default 10), so a rotation reaches every instance within that time. Admin keys are stored as SHA-256 hashes. Token secrets must be readable by the server, so encrypt the `tenants` table column at rest in production. Events are tagged with their tenant, and the realtime hub never delivers across tenants.

## Admin console

Open `/admin` and sign in with a tenant admin key. The key stays in that browser tab only. The console covers:

* **Overview**: system balances and a reconciliation check.
* **Accounts**: search accounts and view entries.
* **Money**: deposits, operator funding, and minting tokens for users.
* **Live**: a feed of every event for this tenant, private ones included.
* **Module panels**: when modules are loaded, panels for markets (open, close, resolve, void) and gaming (rounds, verify, player KYC and limits).

It is one static HTML file with no build step and no external requests. It is served with a strict Content-Security-Policy, and all data is rendered as text.

## Accounts

The `kind` column is a free string. Core kinds are `user` (never negative), `operator` (business bankroll or revenue), `escrow` (held for open obligations) and `external` (the outside world, may go negative). Modules may add their own kinds or per-object escrow accounts, e.g. `owner_id="market:<id>"`.

## API

| Method | Path | Auth |
|---|---|---|
| POST | `/v1/accounts` | Bearer |
| GET | `/v1/accounts/me`, `/v1/accounts/me/entries` | Bearer |
| POST | `/v1/withdrawals`, `/v1/transfers` | Bearer + `Idempotency-Key` |
| POST | `/v1/admin/deposits`, `/v1/admin/operator/fund` | `X-Admin-Key` + `Idempotency-Key` |
| GET | `/v1/admin/reconciliation`, `/v1/admin/system-accounts`, `/v1/admin/whoami` | `X-Admin-Key` |
| GET | `/v1/admin/accounts?owner_id=&kind=&currency=`, `/v1/admin/accounts/{id}/entries` | `X-Admin-Key` |
| POST | `/v1/admin/tokens` `{user_id}` | `X-Admin-Key` |
| GET | `/v1/admin/stream` (SSE, all events of the tenant) | `X-Admin-Key` |
| GET / WS | `/v1/stream/sse`, `/v1/stream/ws?token=` | optional |

A replayed request returns the original result with `Idempotent-Replayed: true`.

## Configuration (`FLE_*`)

| Variable | Default | Purpose |
|---|---|---|
| `FLE_DATABASE_URL` | local PostgreSQL | asyncpg URL |
| `FLE_REDIS_URL` | `redis://localhost:6379/0` | Empty means in-process bus (single instance) |
| `FLE_TOKEN_SECRET`, `FLE_ADMIN_API_KEY` | dev values | Required when `FLE_ENV=production` |
| `FLE_DEFAULT_CURRENCY` | `THB` | |
| `FLE_NON_CASHABLE_CURRENCIES` | `[]` | e.g. `["PTS"]`: no withdrawals |
| `FLE_NON_TRANSFERABLE_CURRENCIES` | `[]` | No user-to-user transfers |
| `FLE_MULTI_TENANT` | `false` | Requires `FLE_PLATFORM_API_KEY` |
| `FLE_PLATFORM_API_KEY` | unset | Enables the platform API |
| `FLE_ENABLE_RLS` | `false` | Install row-level-security policies at startup |

Bearer tokens are `[<tenant>/]<user_id>.<HMAC>` (`gateway.auth.issue_token`). Swap `resolve_token` for your JWT/OIDC validator.

## Writing a module

```python
from ledger_core.app import Module
from ledger_core.ledger.service import post_transaction, Posting

# Models: class Order(TenantScoped, Base) to get tenant isolation for free.
# Migrations: ship a migrations/ folder and register a ledger_core.migrate.Component under the
# "ledger_core.migrations" entry point (see points_predict/schema.py and its pyproject.toml).
def module() -> Module:
    return Module(name="orders", routers=[router], public_topic_prefixes=("order.",),
                  deposit_guards=[my_guard], setup=lambda app: setattr(app.state, "orders", OrdersService()))
```

## Known limits

* `operator` and `escrow` rows are hot spots under very high write rates. Shard them or use per-object escrow.
* Schema changes go through Alembic (`fle-migrate`, see `INSTALL.md`). `FLE_AUTO_CREATE_SCHEMA` is for development only.
* Dead-lettered outbox rows (`attempts >= FLE_OUTBOX_MAX_ATTEMPTS`) need an operator replay tool.
* Tenants share one database (row-level isolation). For clients that require a physically separate database, run one deployment per client.
