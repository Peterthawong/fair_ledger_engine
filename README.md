# fair_ledger_engine

Double-entry ledger + provably fair (commit-reveal) dice engine, transactional outbox, and realtime push (WebSocket / SSE) on FastAPI, PostgreSQL and Redis.

```
app/
├── gateway/   # ก้อนที่ 3: FastAPI routers, auth/idempotency headers, WebSocket/SSE hub
├── ledger/    # ก้อนที่ 1: SQLAlchemy models, double-entry entries, locking, state machine
├── engine/    # ก้อนที่ 2: RNG/commit-reveal, simulation, outbox worker, pub/sub publisher
└── main.py    # ประกอบแอปและ lifecycle ของ worker / event bus
```

## Quick start

```bash
docker compose up -d                 # PostgreSQL 16 + Redis 7
pip install -e ".[dev]"
uvicorn app.main:app --reload        # schema is auto-created in dev (FLE_AUTO_CREATE_SCHEMA)
pytest -q                            # needs Postgres; creates fair_ledger_test automatically
python -m app.engine.simulation --rounds 200000 --target 5000
```

Configuration is env vars with prefix `FLE_` (see `app/config.py`). With `FLE_ENV=production`, `FLE_TOKEN_SECRET` and `FLE_ADMIN_API_KEY` must be set. Set `FLE_REDIS_URL=` (empty) to use the in-process bus for a single instance.

## Guarantees and how they are enforced

| Guarantee | Mechanism |
|---|---|
| Every transaction balances | `post_transaction` rejects postings that don't sum to 0, single-leg, zero-amount, or mixed-currency; `reconcile()` re-checks from entries |
| Wallets never overdraw | Pre-check under row lock + DB `CHECK (allow_negative OR balance >= 0)` |
| No deadlocks between postings | Accounts locked `FOR UPDATE` in ascending id order; settlement pre-locks all accounts; lock order is always round → accounts; deadlock/serialization errors are retried |
| Exactly-once money movement | Unique `idempotency_key` per journal transaction + `pg_advisory_xact_lock` on the key; same key + different body → `409 idempotency_conflict` |
| Exactly-once settlement | Round/bet state machine (`OPEN → LOCKED → SETTLED / CANCELLED`, `PLACED → WON / LOST / REFUNDED`) under `FOR UPDATE`; per-bet settle keys |
| Settlement can't fail for lack of funds | At bet time the full potential payout moves into escrow (stake from user + reserve from house) |
| Events never lost or phantom | Outbox row written in the same DB transaction; worker relays with `FOR UPDATE SKIP LOCKED`, at-least-once, dedupe by `event_id` |
| Fair outcome | Server commits `SHA256(server_seed)` before bets; client seed = hash of all bet seeds at lock; result = HMAC-SHA256 + rejection sampling (no modulo bias); seed revealed at settle; `GET /v1/rounds/{id}/verify` |

## Money flow (dice, `reserve = potential_payout − stake`)

| Step | user | house | escrow |
|---|---|---|---|
| place | −stake | −reserve | +potential |
| win | +potential | | −potential |
| lose | | +potential | −potential |
| refund (cancel) | +stake | +reserve | −potential |

## API

All mutating endpoints need an `Idempotency-Key` header (8-128 chars). Replays return the original result with `Idempotent-Replayed: true`.

| Method | Path | Auth |
|---|---|---|
| POST | `/v1/accounts` | Bearer |
| GET | `/v1/accounts/me`, `/v1/accounts/me/entries` | Bearer |
| POST | `/v1/withdrawals`, `/v1/transfers` | Bearer + key |
| GET | `/v1/rounds/{id}`, `/v1/rounds/{id}/verify` | public |
| POST | `/v1/rounds/{id}/bets` | Bearer + key |
| GET | `/v1/rounds/{id}/bets/me` | Bearer |
| POST | `/v1/admin/deposits`, `/v1/admin/house/fund` | `X-Admin-Key` + key |
| POST | `/v1/admin/rounds`, `/v1/admin/rounds/{id}/lock\|settle\|cancel` | `X-Admin-Key` |
| GET | `/v1/admin/reconciliation`, `/v1/admin/system-accounts` | `X-Admin-Key` |
| GET | `/v1/stream/sse?topics=round.,bet.` | optional Bearer |
| WS | `/v1/stream/ws?token=...&topics=...` | optional token |

Bearer tokens are `<user_id>.<HMAC>`; generate with `app.gateway.auth.issue_token(user_id, secret)`. Replace `verify_token` with a JWT/OIDC validator for real deployments.

Stream routing: `round.*` events are public; `bet.*` / `ledger.*` events go only to users listed in the event's `audience` (stripped before delivery). Slow clients are dropped (SSE `event: overflow`, WS close 1013) and should re-sync via REST.

## Tests

| File | Covers |
|---|---|
| `test_concurrency.py` | 50 parallel withdrawals (exactly 33 succeed), opposite-direction transfers (no deadlock), random transfer storm (money conserved), parallel bets racing a lock |
| `test_idempotency.py` | replay, conflicting replay, 25 concurrent duplicates → 1 posting, bet replay after lock, settle exactly once |
| `test_state_transition.py` | full transition table, lifecycle enforcement, cancel refunds |
| `test_rng_fairness.py` | commit/verify, tamper detection, chi-square uniformity, no modulo bias, simulated RTP ≈ 99% |
| `test_outbox_and_api.py` | outbox ordering + retry, hub audience routing, end-to-end round over HTTP |

## Known limits / next steps

- `house` and `escrow` rows are hot spots: every bet locks them. For high throughput, shard them (N sub-accounts chosen by hash) or batch bets per round.
- Server seeds are stored in plaintext until reveal; encrypt at rest (KMS) in production.
- Schema is created with `create_all`; add Alembic migrations before the first production deploy.
- Dead-lettered outbox rows (`attempts >= FLE_OUTBOX_MAX_ATTEMPTS`) need an operator replay tool.
