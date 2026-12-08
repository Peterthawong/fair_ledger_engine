# ledger-core (part 1)

A double-entry wallet and points ledger on FastAPI, PostgreSQL and Redis. Use it for anything that moves balances: loyalty points, in-game currency, marketplace escrow, tips or credits.

```
ledger_core/
├── ledger/     # models, post_transaction, locking, reconciliation, StateMachine
├── events/     # transactional outbox worker, Redis / in-memory bus, WebSocket/SSE hub
├── gateway/    # FastAPI routers, bearer auth, Idempotency-Key, error mapping
├── app.py      # create_app(modules=[...]) + lifecycle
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

## Accounts

The `kind` column is a free string. Core kinds are `user` (never negative), `operator` (business bankroll or revenue), `escrow` (held for open obligations) and `external` (the outside world, may go negative). Modules may add their own kinds or per-object escrow accounts, e.g. `owner_id="market:<id>"`.

## API

| Method | Path | Auth |
|---|---|---|
| POST | `/v1/accounts` | Bearer |
| GET | `/v1/accounts/me`, `/v1/accounts/me/entries` | Bearer |
| POST | `/v1/withdrawals`, `/v1/transfers` | Bearer + `Idempotency-Key` |
| POST | `/v1/admin/deposits`, `/v1/admin/operator/fund` | `X-Admin-Key` + `Idempotency-Key` |
| GET | `/v1/admin/reconciliation`, `/v1/admin/system-accounts` | `X-Admin-Key` |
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

Bearer tokens are `<user_id>.<HMAC>` (`gateway.auth.issue_token`). Swap `verify_token` for your JWT/OIDC validator.

## Writing a module

```python
from ledger_core.app import Module
from ledger_core.ledger.service import post_transaction, Posting

def module() -> Module:
    return Module(name="orders", routers=[router], public_topic_prefixes=("order.",),
                  deposit_guards=[my_guard], setup=lambda app: setattr(app.state, "orders", OrdersService()))
```

## Known limits

* `operator` and `escrow` rows are hot spots under very high write rates. Shard them or use per-object escrow.
* The schema uses `create_all`; add Alembic before production.
* Dead-lettered outbox rows (`attempts >= FLE_OUTBOX_MAX_ATTEMPTS`) need an operator replay tool.
* Multi-tenant (one deployment, many clients) is not built in yet.
