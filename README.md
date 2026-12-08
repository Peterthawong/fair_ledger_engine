# fair_ledger_engine

Three products on one double-entry ledger core. Each folder is its own Python package with its own tests, and can be sold or deployed separately.

| Part | Folder | What it is | Who buys it |
|---|---|---|---|
| 1 | [`ledger_core/`](ledger_core/) | Wallet / points ledger: double-entry, row locking, idempotency, transactional outbox, WebSocket/SSE, **multi-tenant with PostgreSQL RLS**, admin console at `/admin` | Loyalty programs, in-game currency, marketplace escrow, tipping, any app that moves balances |
| 2 | [`points_predict/`](points_predict/) | Free-to-play pari-mutuel prediction markets in **non-cashable** points | Brands, sports fan communities, media, marketing campaigns |
| 3 | [`licensed_gaming/`](licensed_gaming/) | Provably fair dice (commit-reveal) + KYC gate, geo-blocking, responsible-gaming limits, self-exclusion, RNG lab doc | Operators that hold a gambling licence in the jurisdiction they serve |

```
fair_ledger_engine/
├── ledger_core/        # ส่วนที่ 1: ledger + outbox + realtime + gateway (ขายเดี่ยวได้)
├── points_predict/     # ส่วนที่ 2: ทายผลด้วยแต้ม แลกเป็นเงินไม่ได้ (pip: points-predict)
├── licensed_gaming/    # ส่วนที่ 3: เกม provably fair + compliance สำหรับผู้มีใบอนุญาต
├── docker-compose.yml  # PostgreSQL 16 + Redis 7
└── Makefile
```

## Quick start

```bash
make up         # PostgreSQL + Redis via docker compose
make install    # editable installs (ledger_core first)
make test       # every package's test suite against real PostgreSQL

uvicorn ledger_core.app:app        # part 1 only
uvicorn points_predict.app:app     # part 1 + 2
uvicorn licensed_gaming.app:app    # part 1 + 3
```

Interactive API docs are at `/docs` on each app. The admin console is at `/admin` (sign in with the admin key; dev default `dev-admin-key-change-me`).

One deployment can serve many clients (`FLE_MULTI_TENANT=true`). Each tenant gets its own admin key and token secret, and isolation is enforced by both the ORM and PostgreSQL row-level security. See [`ledger_core/README.md`](ledger_core/README.md#multi-tenancy).

## How the parts fit

`ledger_core.app.create_app(modules=[...])` takes `Module` objects. A module contributes routers, public event-topic prefixes, deposit guards and a `setup` hook. Parts 2 and 3 are modules. A buyer can write their own module the same way: declare models on `ledger_core.ledger.db.Base`, move money only through `post_transaction`, and drive state with `StateMachine`.

```python
from ledger_core.app import create_app
from points_predict.module import module as points
app = create_app(settings, modules=[points()])
```

## Tests (122)

| Package | Tests | Highlights |
|---|---|---|
| ledger_core | 24 | 50 parallel withdrawals never overdraw; opposite-direction transfers don't deadlock; 25 duplicate requests → 1 posting; outbox retry and ordering; non-cashable currencies; tenant isolation (ORM, RLS with a non-superuser role, tokens, hub, platform API, key rotation) |
| points_predict | 31 | Pari-mutuel conservation on random pools; concurrent predictions + duplicates; void/no-winner refunds; daily bonus once per day; app refuses to start if points are cashable; markets isolated per tenant |
| licensed_gaming | 67 | Chi-square uniformity, no modulo bias, RTP simulation; pinned RNG vectors (OpenSSL cross-checked); full state tables; concurrent bets vs a loss limit (exactly 5 of 10 pass); geo-block fails closed |

## Legal note

`licensed_gaming` blocks Thailand (`TH`) by default and fails closed when the country is unknown. Real-money gambling software must only be supplied to operators licensed where they serve players. Get legal advice for each market before selling parts 2 or 3. Part 2 must stay free-to-play: its points can't be withdrawn or transferred, and the app refuses to start otherwise.

Choose and add a LICENSE file before distributing.
