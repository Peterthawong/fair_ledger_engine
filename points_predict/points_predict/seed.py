"""Fill an empty database with sample markets, fans and picks, and print a player token.

    fle-migrate upgrade
    python -m points_predict.seed          # uses FLE_DATABASE_URL / FLE_TOKEN_SECRET
    uvicorn points_predict.app:app         # then open /play and paste the printed token

Everything it creates is sample data. Safe to run once per database (it refuses if markets exist).
"""

from __future__ import annotations

import argparse
import asyncio
import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from ledger_core.gateway.auth import issue_token
from ledger_core.ledger.db import make_engine, make_sessionmaker, run_in_transaction
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, system_accounts

from .app import points_core_settings
from .config import PointsSettings
from .models import Market
from .service import PointsService

FANS = ["mia", "kenji", "ava", "leo", "noah", "zara", "ivan", "priya", "omar", "lucia", "ben", "sofia"]
MARKETS = [
    ("Harbor City FC vs Northgate United", ["Harbor City", "Draw", "Northgate"], timedelta(minutes=45), [5, 2, 4]),
    ("Who lifts the Coastal Cup?", ["Red Comets", "Blue Herons", "Iron Gulls", "Night Owls"], timedelta(days=1), [4, 3, 2, 1]),
    ("Total goals tonight: over or under 2.5?", ["Over 2.5", "Under 2.5"], timedelta(minutes=45), [3, 2]),
    ("Player of the season", ["D. Okafor", "L. Tanaka", "R. Silva"], timedelta(days=3), [3, 2, 2]),
    ("Opening match: Lakeside vs Harbor City", ["Lakeside", "Draw", "Harbor City"], timedelta(minutes=30), [2, 1, 3]),
]


async def seed(player: str = "alice", start_points: int = 500, rng_seed: int = 7) -> str:
    settings = points_core_settings()
    points = PointsService(PointsSettings())
    cur = points.settings.currency
    engine = make_engine(settings.database_url)
    sm = make_sessionmaker(engine)
    rnd = random.Random(rng_seed)

    async def grant(s, user: str, amount: int, key: str) -> None:  # type: ignore[no-untyped-def]
        acct = await get_or_create_account(s, user, AccountKind.USER, cur)
        sys = await system_accounts(s, cur)
        await post_transaction(
            s, idempotency_key=key, kind="points.grant",
            postings=[Posting(sys.external.id, -amount), Posting(acct.id, amount)],
        )

    try:
        if await run_in_transaction(sm, lambda s: s.scalar(select(func.count()).select_from(Market))):
            raise SystemExit("markets already exist; seed only an empty database")

        await run_in_transaction(sm, lambda s: grant(s, player, start_points, f"seed-grant-{player}"))
        for i, fan in enumerate(FANS):
            await run_in_transaction(sm, lambda s, f=fan, i=i: grant(s, f, 900 + i * 173 % 1400, f"seed-grant-{f}"))

        ids = []
        for title, outcomes, closes, _ in MARKETS:
            m = await run_in_transaction(
                sm, lambda s, t=title, o=outcomes, c=closes: points.open_market(
                    s, title=t, outcomes=o, closes_at=datetime.now(UTC) + c, rake_bp=500, meta={"sample": True}
                )
            )
            ids.append(m.id)

        for mi, (_, outcomes, _, bias) in enumerate(MARKETS):
            for k, fan in enumerate(FANS):
                outcome = rnd.choices(range(len(outcomes)), weights=bias)[0]
                stake = 10 * rnd.randint(1, 15)
                await run_in_transaction(
                    sm, lambda s, f=fan, o=outcome, st=stake, mi=mi, k=k: points.predict(
                        s, user_id=f, market_id=ids[mi], outcome=o, stake=st, idempotency_key=f"seed-{mi}-{k}"
                    )
                )

        await run_in_transaction(sm, lambda s: points.predict(
            s, user_id=player, market_id=ids[0], outcome=0, stake=50, idempotency_key="seed-player-0"))
        await run_in_transaction(sm, lambda s: points.predict(
            s, user_id=player, market_id=ids[4], outcome=2, stake=60, idempotency_key="seed-player-4"))
        await run_in_transaction(sm, lambda s: points.close_market(s, ids[3]))
        await run_in_transaction(sm, lambda s: points.close_market(s, ids[4]))
        await run_in_transaction(sm, lambda s: points.resolve_market(s, ids[4], 2))
    finally:
        await engine.dispose()
    return issue_token(player, settings.token_secret)


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--player", default="alice")
    parser.add_argument("--points", type=int, default=500)
    args = parser.parse_args()
    token = asyncio.run(seed(args.player, args.points))
    print(f"Sample data created. Player token for {args.player!r} (paste it on /play):\n{token}")


if __name__ == "__main__":  # pragma: no cover
    main()
