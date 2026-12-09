# points-predict (part 2)

Free-to-play prediction markets ("who wins the match?") paid in **points that can't be cashed out or transferred**. Built on `ledger-core`.

## Fan page and demo

![Player page](../docs/screenshots/play-desktop.png)

* **`/play`** is a ready-made, mobile-friendly fan page. Players can:
  * see live pools and odds and pick an outcome
  * get an estimated return before they confirm
  * claim the daily bonus, follow their picks and see the leaderboard
  * see results arrive instantly over SSE
* Players sign in with a token minted by your backend (`issue_token`) or `POST /v1/admin/tokens`. Restyle it by changing the CSS variables at the top of `static/play.html` (`--brand`, team colours, fonts).
* **Sample data:** `python -m points_predict.seed` fills an empty database with markets, fans and picks, and prints a player token.
* **Online demo:** `python scripts/build_demo.py` builds `dist/demo/index.html`. It is the same page with an in-browser simulation (simulated fans and an operator bar to close and settle markets), so you can host it anywhere static.

## How it works

* **Pari-mutuel:** every market has its own escrow account. Winners split the pool in proportion to their stakes. The operator never takes the other side, so it carries no risk, and the odds are the crowd's (`implied_multiplier` in `GET /v1/markets/{id}`).
* An optional `rake_bp` is a **points sink** that goes to the operator account to control inflation. It is not revenue.
* If nobody picked the winning outcome, or the market is voided, everyone is refunded. After settlement the market escrow is exactly 0.
* Points come in through `POST /v1/points/daily-bonus` (once per user per UTC day, enforced by the ledger idempotency key) or operator grants (`POST /v1/admin/deposits` with currency `PTS`).
* The app **refuses to start** unless the points currency is in both `FLE_NON_CASHABLE_CURRENCIES` and `FLE_NON_TRANSFERABLE_CURRENCIES`. `points_predict.app` sets both for you.

States: market `open → closed → resolved`, or `open/closed → void`. Prediction `placed → won | lost | refunded`.

## API

| Method | Path | Auth |
|---|---|---|
| GET | `/v1/markets?state=open&state=closed` (list with pools) | public |
| GET | `/v1/markets/{id}` (pools + implied multipliers) | public |
| POST | `/v1/markets/{id}/predictions` `{outcome, stake}` | Bearer + `Idempotency-Key` |
| GET | `/v1/markets/{id}/predictions/me` | Bearer |
| POST | `/v1/points/daily-bonus` | Bearer |
| GET | `/v1/points/me/predictions` (with market title and outcome) | Bearer |
| GET | `/play` (fan page) | token entered on the page |
| GET | `/v1/points/leaderboard` | public |
| POST | `/v1/admin/markets` `{title, outcomes, closes_at?, rake_bp?, meta?}` | `X-Admin-Key` |
| POST | `/v1/admin/markets/{id}/close`, `/resolve` `{winning_outcome}`, `/void` | `X-Admin-Key` |

Public events are `market.opened`, `market.pools`, `market.closed`, `market.resolved` and `market.voided`. Private events are `prediction.placed` and `prediction.settled`.

## Configuration (`FLE_POINTS_*`)

`CURRENCY` (default `PTS`), `DAILY_BONUS` (100), `MIN_STAKE`, `MAX_STAKE`, `DEFAULT_RAKE_BP` (0), `MAX_OUTCOMES` (20).

## Before running a campaign with prizes

If points can be redeemed for physical prizes, check local sales-promotion and lucky-draw rules in each country. In Thailand, prize draws generally need a permit. Keep points non-purchasable to stay clearly free-to-play.
