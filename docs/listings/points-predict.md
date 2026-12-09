# Listing: Points Predict

> Copy for Polar / Gumroad / your own site, and for pitching brands, clubs and media directly. Replace everything in `[brackets]`.

## Title

**Points Predict: free-to-play prediction games for fan engagement (self-hosted)**

## Tagline

Let your audience predict match results, award shows or product launches with points, not money. Leaderboards, live updates and zero house risk.

## Try it

**Live demo:** [link to your published demo]. It is the real fan page with simulated fans, and you can settle the match yourself from the demo bar.

Screenshots: `docs/screenshots/play-desktop.png`, `play-phone-result.png`, `play-dark.png`, `admin-live-feed.png`.

## Description

Prediction games keep fans coming back, but building one properly is harder than it looks. You need:

* points that add up
* odds that are fair
* results that update live
* no way for anyone to cash points out (that would make it gambling)

Points Predict is a ready-made prediction-market backend. You run the markets; your audience predicts with points.

* **Pari-mutuel, so no house risk.** Winners split the pool in proportion to their stakes. You never take the other side. Odds come from the crowd and are shown live as implied multipliers.
* **Free-to-play by design.**
  * Points can't be withdrawn or transferred between users.
  * The app **refuses to start** if that protection is switched off.
  * Users earn points through a daily bonus, or you grant them.
* **Fair settlement.**
  * Each market has its own escrow account, which ends at exactly zero after settlement.
  * If nobody picked the winner, or a market is voided, everyone is refunded automatically.
  * An optional rake works as a points sink to control inflation.
* **Live everywhere.** WebSocket and SSE events for pools, results and each user's own predictions.
* **A fan page included (`/play`).** Mobile-first, live odds, estimated return before confirming, daily bonus, "your picks" and a leaderboard. Restyle it with a few CSS variables.
* **Sample data in one command** (`python -m points_predict.seed`), so your first demo to a client takes minutes.
* **Admin console** for opening, closing, resolving and voiding markets, granting points and watching activity live.
* **Multi-tenant.** Run one deployment for many brands or clients, with isolation enforced by both the ORM and PostgreSQL row-level security.
* Built on **Ledger Core** (included): a double-entry, exactly-once ledger with migrations, Docker and CI.

## Ideal for

Sports clubs and leagues · sports media and fan pages · brand campaigns around big tournaments · streamers and communities · internal engagement games

## Tested

[32] automated tests on PostgreSQL for this package, plus [25] for Ledger Core. They cover pari-mutuel conservation on random pools, concurrent and duplicate predictions, refunds, tenant isolation and migrations.

## Licence options (suggested structure, set your own prices)

| Tier | Includes |
|---|---|
| **Single brand** `[$___]` | Source, one production deployment, 6 months of updates |
| **Agency / multi-brand** `[$___]` | Unlimited client deployments, 12 months of updates |
| **Set-up service** `[$___]` | We deploy it on your infrastructure and connect your login |

## Important

Points Predict is designed to stay outside gambling rules: points have no cash value and cannot be bought or transferred. If you give **prizes**, sweepstakes and prize-promotion rules in your country apply. Check them before launching a campaign.

[Refund policy] · [Support email] · [Demo link]
