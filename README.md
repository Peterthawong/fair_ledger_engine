# fair_ledger_engine

Three products on one double-entry ledger core. Each folder is its own Python package with its own tests, and can be sold or deployed separately.

| Part | Folder | What it is | Who buys it |
|---|---|---|---|
| 1 | [`ledger_core/`](ledger_core/) | Wallet / points ledger: double-entry, row locking, idempotency, transactional outbox, WebSocket/SSE, **multi-tenant with PostgreSQL RLS**, admin console at `/admin` | Loyalty programs, in-game currency, marketplace escrow, tipping, any app that moves balances |
| 2 | [`points_predict/`](points_predict/) | Free-to-play pari-mutuel prediction markets in **non-cashable** points, with a ready fan page at `/play` and a static online demo (`scripts/build_demo.py`) | Brands, sports fan communities, media, marketing campaigns |
| 3 | [`licensed_gaming/`](licensed_gaming/) | Provably fair dice (commit-reveal) + KYC gate, geo-blocking, responsible-gaming limits, self-exclusion, RNG lab doc | Operators that hold a gambling licence in the jurisdiction they serve |

```
fair_ledger_engine/
├── ledger_core/        # ส่วนที่ 1: ledger + outbox + realtime + gateway (ขายเดี่ยวได้)
├── points_predict/     # ส่วนที่ 2: ทายผลด้วยแต้ม แลกเป็นเงินไม่ได้ (pip: points-predict)
├── licensed_gaming/    # ส่วนที่ 3: เกม provably fair + compliance สำหรับผู้มีใบอนุญาต
├── docs/listings/      # product listing copy (Polar / Gumroad / B2B one-pager)
├── Dockerfile          # one image, pick packages with --build-arg PACKAGES=...
├── docker-compose.yml  # PostgreSQL 16 + Redis 7 (+ the app with --profile app)
├── INSTALL.md          # install, configuration, migrations, production checklist
└── Makefile
```

## Quick start

```bash
# Everything in Docker (migrates on start):
FLE_APP=points_predict.app:app docker compose --profile app up --build

# Or locally:
make up         # PostgreSQL + Redis via docker compose
make install    # editable installs (ledger_core first)
fle-migrate upgrade
uvicorn points_predict.app:app     # or ledger_core.app:app / licensed_gaming.app:app
make test       # every package's test suite against real PostgreSQL
```

The full guide, including the production checklist, is [`INSTALL.md`](INSTALL.md).

Interactive API docs are at `/docs` on each app. The admin console is at `/admin` (sign in with the admin key; dev default `dev-admin-key-change-me`).

One deployment can serve many clients (`FLE_MULTI_TENANT=true`). Each tenant gets its own admin key and token secret, and isolation is enforced by both the ORM and PostgreSQL row-level security. See [`ledger_core/README.md`](ledger_core/README.md#multi-tenancy).

## How the parts fit

`ledger_core.app.create_app(modules=[...])` takes `Module` objects. A module contributes routers, public event-topic prefixes, deposit guards and a `setup` hook. Parts 2 and 3 are modules. A buyer can write their own module the same way: declare models on `ledger_core.ledger.db.Base`, move money only through `post_transaction`, and drive state with `StateMachine`.

```python
from ledger_core.app import create_app
from points_predict.module import module as points
app = create_app(settings, modules=[points()])
```

## Tests (126)

| Package | Tests | Highlights |
|---|---|---|
| ledger_core | 25 | 50 parallel withdrawals never overdraw; opposite-direction transfers don't deadlock; 25 duplicate requests → 1 posting; outbox retry and ordering; non-cashable currencies; tenant isolation (ORM, RLS with a non-superuser role, tokens, hub, platform API, key rotation); migrations match the models and downgrade cleanly |
| points_predict | 33 | Pari-mutuel conservation on random pools; concurrent predictions + duplicates; void/no-winner refunds; daily bonus once per day; app refuses to start if points are cashable; markets isolated per tenant |
| licensed_gaming | 68 | Chi-square uniformity, no modulo bias, RTP simulation; pinned RNG vectors (OpenSSL cross-checked); full state tables; concurrent bets vs a loss limit (exactly 5 of 10 pass); geo-block fails closed |

## Legal note

`licensed_gaming` blocks Thailand (`TH`) by default and fails closed when the country is unknown. Real-money gambling software must only be supplied to operators licensed where they serve players. Get legal advice for each market before selling parts 2 or 3. Part 2 must stay free-to-play: its points can't be withdrawn or transferred, and the app refuses to start otherwise.

Every package also has a migration test that fails if its models and Alembic migrations drift apart. CI (GitHub Actions) runs all suites on PostgreSQL, then builds and smoke-tests the Docker image.

Choose and add a LICENSE file before distributing.
