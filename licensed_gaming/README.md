# licensed-gaming (part 3)

A provably fair dice engine with compliance controls, for **operators licensed in the jurisdictions they serve**. Built on `ledger-core`.

> Thailand (`TH`) is blocked by default, and unknown locations are blocked (fail closed). Only configure countries covered by the operator's licence.

## Fairness

Commit-reveal. The server publishes `SHA-256(server_seed)` before any bet. The client seed combines all players' seeds and is fixed when the round locks. The result comes from HMAC-SHA256 with rejection sampling, so there is no modulo bias. The seed is revealed at settlement, and `GET /v1/rounds/{id}/verify` recomputes everything. Full spec and pinned test vectors are in [`docs/RNG_CERTIFICATION.md`](docs/RNG_CERTIFICATION.md).

Money flow: when a bet is placed, its full potential payout (stake plus an operator reserve) moves into escrow, so settlement can never fail for lack of funds.

## Compliance controls

| Control | Behaviour |
|---|---|
| KYC gate | Bets and deposits are blocked until the operator sets `kyc_status=verified` (`FLE_GAMING_REQUIRE_KYC`) |
| Geo-blocking | Edge header (`CF-IPCountry` by default) **and** the KYC country are both checked; `XX`/`T1`/missing are blocked; optional allow-list for the licence footprint |
| Max stake per bet | Per-player limit |
| Loss limit | Rolling window (24 h). Open bets count as full exposure. Enforced under a profile row lock, so concurrent bets can't slip past |
| Deposit limit | Rolling window. Plugged into the core deposit endpoint as a deposit guard |
| Self-exclusion | 1-3650 days. Can only be extended through the API |
| Limit changes | Players can only lower their limits; raising a limit is an operator action |

## API

| Method | Path | Auth |
|---|---|---|
| GET | `/v1/rounds/{id}`, `/v1/rounds/{id}/verify` | public |
| POST | `/v1/rounds/{id}/bets` `{stake, target, client_seed?}` | Bearer + `Idempotency-Key` + geo header |
| GET | `/v1/rounds/{id}/bets/me` | Bearer |
| GET / PUT / POST | `/v1/gaming/me`, `/v1/gaming/me/limits`, `/v1/gaming/me/self-exclude` | Bearer |
| POST | `/v1/admin/rounds`, `/v1/admin/rounds/{id}/lock`, `/settle`, `/cancel` | `X-Admin-Key` |
| PUT | `/v1/admin/gaming/players/{user_id}` (KYC result, country, limits) | `X-Admin-Key` |

## Configuration (`FLE_GAMING_*`)

`HOUSE_EDGE_BP` (100), `MIN_STAKE`, `MAX_STAKE`, `REQUIRE_KYC` (true), `COUNTRY_HEADER` (`CF-IPCountry`), `ALLOW_UNKNOWN_COUNTRY` (false), `ALLOWED_COUNTRIES` (`[]`), `BLOCKED_COUNTRIES` (`["TH"]`), `LIMIT_WINDOW_HOURS` (24).

## What an operator still needs before going live

* RNG and game certification of the exact build by an accredited lab, plus a supplier (B2B) licence where the regulator requires one.
* A real KYC/AML provider integration that calls the admin player endpoint, and payment-provider webhooks that call deposits.
* Encryption of `gaming_rounds.server_seed` at rest, Alembic migrations, and audit-log retention per the licence.
* Make sure the edge (e.g. Cloudflare) overwrites the country header, so clients can't set it themselves.
