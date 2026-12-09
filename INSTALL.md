# Installation and deployment guide

This guide covers running the Fair Ledger Engine packages locally, with Docker, and in production.

| Package | Run with `FLE_APP=` |
|---|---|
| `ledger_core` (wallet / points ledger) | `ledger_core.app:app` |
| `ledger_core` + `points_predict` | `points_predict.app:app` |
| `ledger_core` + `licensed_gaming` | `licensed_gaming.app:app` |

Requirements: Python 3.11+, PostgreSQL 14+ (16 recommended), Redis 6+ (optional for a single instance). Docker is optional.

---

## 1. Try it in five minutes (Docker)

```bash
git clone <your copy of this repository> fair_ledger_engine && cd fair_ledger_engine
FLE_APP=points_predict.app:app docker compose --profile app up --build
```

Then open:

* `http://localhost:8000/admin`: admin console. Sign in with `dev-admin-key-change-me`.
* `http://localhost:8000/docs`: interactive API documentation.

The container runs database migrations before it starts serving. Stop with `Ctrl+C`; `docker compose --profile app down -v` also deletes the data.

To build an image with only the packages you need:

```bash
docker build --build-arg PACKAGES="ledger_core points_predict" -t my-ledger .
```

## 2. Local development (without Docker for the app)

```bash
docker compose up -d postgres redis          # or use your own PostgreSQL / Redis
python -m venv .venv && . .venv/bin/activate
make install                                 # editable installs, ledger_core first
fle-migrate upgrade                          # create / upgrade the schema
uvicorn points_predict.app:app --reload
make test                                    # all test suites against PostgreSQL
```

In development `FLE_AUTO_CREATE_SCHEMA=true` (the default) also creates missing tables at start-up. Turn it off anywhere real data lives and use migrations instead.

## 3. Configuration

All settings are environment variables. Core settings use the `FLE_` prefix; module settings use `FLE_POINTS_` and `FLE_GAMING_`. A `.env` file in the working directory is also read.

| Variable | Default | Notes |
|---|---|---|
| `FLE_ENV` | `dev` | Set `production` to refuse dev secrets |
| `FLE_DATABASE_URL` | local PostgreSQL | `postgresql+asyncpg://user:pass@host:5432/db` |
| `FLE_REDIS_URL` | `redis://localhost:6379/0` | Required with more than one app instance. Empty = in-process bus |
| `FLE_ADMIN_API_KEY` | dev value | Single-tenant admin key. **Change it** |
| `FLE_TOKEN_SECRET` | dev value | Signs user tokens. **Change it** (`openssl rand -base64 48`) |
| `FLE_DEFAULT_CURRENCY` | `THB` | ISO code or your own (e.g. `PTS`) |
| `FLE_AUTO_CREATE_SCHEMA` | `true` | Use `false` in production; the Docker image already does |
| `FLE_MULTI_TENANT` | `false` | One deployment, many clients (see §6) |
| `FLE_PLATFORM_API_KEY` | unset | Required for multi-tenant mode |
| `FLE_ENABLE_RLS` | `false` | Install PostgreSQL row-level-security policies (see §5) |
| `FLE_MIGRATE_ON_START` | `true` (Docker) | Entrypoint runs `fle-migrate upgrade` before serving |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` (Docker) | IPs of your reverse proxy, so client IPs are trusted correctly |

Each package README lists its own settings.

## 4. Database migrations

Every package keeps its own migration history and Alembic version table (`alembic_version_core`, `alembic_version_points`, `alembic_version_gaming`), so you can install any combination of packages.

```bash
fle-migrate components            # installed packages and their tables
fle-migrate upgrade               # everything to the latest version (dependency order)
fle-migrate upgrade --rls         # ... and (re)install row-level-security policies
fle-migrate current               # current version of each package
fle-migrate downgrade points -1   # step one package back
```

`fle-migrate upgrade` runs in **one transaction under a PostgreSQL advisory lock**. Several replicas can start at the same time: one migrates, the others wait and then find nothing to do. If any step fails, nothing is applied.

**Upgrading to a new release:** back up the database, install the new packages (or pull the new image), then run `fle-migrate upgrade`. The Docker image does this on start.

**If you change the models yourself:** `fle-migrate revision <component> -m "what changed"` autogenerates a migration. Review it, then run the migration test (`tests/test_migrations.py`), which fails if models and migrations drift apart.

## 5. Production checklist

1. **Secrets.** Set `FLE_ENV=production`, plus strong values for `FLE_ADMIN_API_KEY` and `FLE_TOKEN_SECRET` (or `FLE_PLATFORM_API_KEY` in multi-tenant mode). Keep them in your secret manager, not in the image.
2. **A dedicated database role** (needed for row-level security to apply, and good practice anyway):

   ```sql
   CREATE ROLE fle_app LOGIN PASSWORD '<strong password>';
   GRANT CONNECT ON DATABASE fair_ledger TO fle_app;
   GRANT USAGE ON SCHEMA public TO fle_app;
   GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO fle_app;  -- no DELETE: the ledger is append-only
   GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO fle_app;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO fle_app;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO fle_app;
   ```

   Run migrations as the schema owner (`fle-migrate upgrade --rls`, e.g. as a release job). Then run the app as `fle_app` with `FLE_MIGRATE_ON_START=false`. Superusers bypass RLS, so never run the app as `postgres`.
3. **TLS and a reverse proxy** (nginx, Caddy, a cloud load balancer) in front of the app. Set `FORWARDED_ALLOW_IPS` to the proxy's address. Allow WebSocket upgrades and disable response buffering for `/v1/stream/` and `/v1/admin/stream` (SSE).
4. **Redis** whenever you run more than one app instance, so realtime events reach every client.
5. **Backups.** Daily PostgreSQL backups plus point-in-time recovery (WAL archiving or your provider's PITR). The ledger is the source of truth for money; test a restore.
6. **Monitoring.**
   * Alert on `GET /healthz`.
   * Alert on `GET /v1/admin/reconciliation` returning `ok: false`. That should never happen, so investigate immediately if it does.
   * Watch the outbox backlog: `SELECT count(*) FROM outbox_events WHERE published_at IS NULL`.
7. **Protect the admin console.** Restrict `/admin` and `/v1/admin/*` to your office or VPN at the proxy if you can.

## 6. Multi-tenant setup (one deployment, many clients)

```bash
export FLE_MULTI_TENANT=true FLE_PLATFORM_API_KEY='<strong platform key>'
curl -X POST https://ledger.example.com/v1/platform/tenants \
  -H "X-Platform-Key: $FLE_PLATFORM_API_KEY" -H 'Content-Type: application/json' \
  -d '{"slug": "acme", "name": "Acme Ltd"}'
```

The response contains the tenant's **admin API key** and **token secret**, shown only once. Give them to the client securely.

* The client's backend signs user tokens with its token secret (see `ledger_core.gateway.auth.issue_token`), or calls `POST /v1/admin/tokens`.
* Unauthenticated reads send `X-Tenant: acme`.
* Rotate keys with `POST /v1/platform/tenants/acme/rotate-keys`.
* Suspend a tenant with `PATCH /v1/platform/tenants/acme {"active": false}`.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `relation "accounts" does not exist` | Run `fle-migrate upgrade` (or set `FLE_AUTO_CREATE_SCHEMA=true` in dev) |
| App refuses to start: `PTS must be listed in FLE_NON_CASHABLE_CURRENCIES` | Use `points_predict.app:app`, which sets it, or add the currency to both lists |
| `X-Tenant header (or ?tenant=) is required` | Multi-tenant mode: send `X-Tenant` on public reads |
| Every admin call returns 403 after a key rotation | Expected. Old keys stop working within `FLE_TENANT_CACHE_TTL` seconds |
| Realtime events only reach some clients | More than one instance without Redis: set `FLE_REDIS_URL` |
| Bets rejected with `compliance_blocked` / `unknown_country` | `licensed_gaming` fails closed. Your proxy must set the country header (`CF-IPCountry` by default) |
