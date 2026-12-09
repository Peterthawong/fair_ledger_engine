"""Free-to-play prediction markets settled pari-mutuel, in non-cashable points.

Pari-mutuel: all stakes on a market go into that market's own escrow account. When the
real-world result is known, the pool (minus an optional rake, which is just a points sink) is
split among the winners in proportion to their stakes. The operator never takes the other side
of a prediction, so it carries no risk and the odds are simply the crowd's.

Money flow (points):
  predict   user  -stake          market escrow +stake
  win       escrow -share         user          +share           share = floor(distributable * stake / W)
  rake+dust escrow -(rake+dust)   operator      +(rake+dust)
  refund    escrow -stake         user          +stake           (void, or nobody picked the winner)

After resolve/void the market escrow balance is exactly 0.
Lock order: market row, then accounts in ascending id order (same rule as ledger_core).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.ledger.errors import InvalidRequest, InvalidTransition, NotFound
from ledger_core.ledger.models import Account, AccountKind
from ledger_core.ledger.service import (
    OutboxMessage,
    Posting,
    PostResult,
    add_outbox,
    check_replay,
    find_transaction,
    fingerprint,
    get_account,
    get_or_create_account,
    lock_accounts,
    post_transaction,
    system_accounts,
)

from .config import PointsSettings
from .models import MARKET_SM, PREDICTION_SM, Market, MarketState, Prediction, PredictionState


def market_view(m: Market, pools: list[int] | None = None) -> dict[str, object]:
    out: dict[str, object] = {
        "market_id": str(m.id),
        "title": m.title,
        "outcomes": m.outcomes,
        "currency": m.currency,
        "state": str(m.state),
        "rake_bp": m.rake_bp,
        "resolved_outcome": m.resolved_outcome,
        "closes_at": m.closes_at.isoformat() if m.closes_at else None,
    }
    if pools is not None:
        out["pools"] = pools
    return out


def prediction_view(p: Prediction) -> dict[str, object]:
    return {
        "prediction_id": str(p.id),
        "market_id": str(p.market_id),
        "user_id": p.user_id,
        "outcome": p.outcome,
        "stake": p.stake,
        "payout": p.payout,
        "state": str(p.state),
        "audience": [p.user_id],
    }


@dataclass(frozen=True)
class Payouts:
    shares: dict[uuid.UUID, int]  # prediction id -> payout
    rake: int
    dust: int


def compute_payouts(predictions: list[Prediction], winning_outcome: int, rake_bp: int) -> Payouts | None:
    """Pure pari-mutuel split. Returns ``None`` when nobody picked the winner (-> refund all)."""
    pool = sum(p.stake for p in predictions)
    winners = [p for p in predictions if p.outcome == winning_outcome]
    winning_stake = sum(p.stake for p in winners)
    if winning_stake == 0:
        return None
    rake = pool * rake_bp // 10_000
    distributable = pool - rake
    shares = {p.id: distributable * p.stake // winning_stake for p in winners}
    dust = distributable - sum(shares.values())
    return Payouts(shares=shares, rake=rake, dust=dust)


class PointsService:
    def __init__(self, settings: PointsSettings | None = None) -> None:
        self.settings = settings or PointsSettings()

    # ------------------------------------------------------------ reads

    async def get_market(self, session: AsyncSession, market_id: uuid.UUID, *, lock: str | None = None) -> Market:
        stmt = select(Market).where(Market.id == market_id).execution_options(populate_existing=True)
        if lock == "update":
            stmt = stmt.with_for_update()
        elif lock == "share":
            stmt = stmt.with_for_update(read=True)
        m = (await session.execute(stmt)).scalar_one_or_none()
        if m is None:
            raise NotFound("market not found", market_id=str(market_id))
        return m

    async def pools(self, session: AsyncSession, market: Market) -> list[int]:
        rows = (
            await session.execute(
                select(Prediction.outcome, func.sum(Prediction.stake))
                .where(Prediction.market_id == market.id, Prediction.state != PredictionState.REFUNDED)
                .group_by(Prediction.outcome)
            )
        ).all()
        totals = [0] * len(market.outcomes)
        for outcome, total in rows:
            totals[outcome] = int(total)
        return totals

    async def pools_for(self, session: AsyncSession, markets: list[Market]) -> dict[uuid.UUID, list[int]]:
        """Pools for many markets in one query."""
        out = {m.id: [0] * len(m.outcomes) for m in markets}
        if not markets:
            return out
        rows = (
            await session.execute(
                select(Prediction.market_id, Prediction.outcome, func.sum(Prediction.stake))
                .where(Prediction.market_id.in_(list(out)), Prediction.state != PredictionState.REFUNDED)
                .group_by(Prediction.market_id, Prediction.outcome)
            )
        ).all()
        for market_id, outcome, total in rows:
            out[market_id][outcome] = int(total)
        return out

    async def list_markets(
        self, session: AsyncSession, *, states: list[MarketState] | None = None, limit: int = 50
    ) -> list[Market]:
        stmt = select(Market)
        if states:
            stmt = stmt.where(Market.state.in_(states))
        stmt = stmt.order_by(Market.closes_at.asc().nulls_last(), Market.created_at.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def user_predictions(
        self, session: AsyncSession, user_id: str, *, limit: int = 50
    ) -> list[tuple[Prediction, Market]]:
        rows = (
            await session.execute(
                select(Prediction, Market)
                .join(Market, Market.id == Prediction.market_id)
                .where(Prediction.user_id == user_id)
                .order_by(Prediction.created_at.desc(), Prediction.id)
                .limit(limit)
            )
        ).all()
        return [(r[0], r[1]) for r in rows]

    async def predictions(
        self, session: AsyncSession, market_id: uuid.UUID, *, user_id: str | None = None
    ) -> list[Prediction]:
        stmt = select(Prediction).where(Prediction.market_id == market_id)
        if user_id is not None:
            stmt = stmt.where(Prediction.user_id == user_id)
        return list((await session.execute(stmt.order_by(Prediction.created_at, Prediction.id))).scalars().all())

    async def leaderboard(self, session: AsyncSession, limit: int = 20) -> list[tuple[str, int]]:
        rows = (
            await session.execute(
                select(Account.owner_id, Account.balance)
                .where(Account.kind == AccountKind.USER, Account.currency == self.settings.currency)
                .order_by(Account.balance.desc(), Account.owner_id)
                .limit(limit)
            )
        ).all()
        return [(r[0], int(r[1])) for r in rows]

    # ------------------------------------------------------------ points issuance

    async def claim_daily_bonus(self, session: AsyncSession, user_id: str, today: date | None = None) -> PostResult:
        """Once per user per UTC day, enforced by the ledger idempotency key."""
        if self.settings.daily_bonus <= 0:
            raise InvalidRequest("daily bonus is disabled")
        today = today or datetime.now(UTC).date()
        cur = self.settings.currency
        user = await get_or_create_account(session, user_id, AccountKind.USER, cur)
        sys = await system_accounts(session, cur)
        return await post_transaction(
            session,
            idempotency_key=f"points.bonus:{user_id}:{today.isoformat()}",
            kind="points.bonus",
            postings=[Posting(sys.external.id, -self.settings.daily_bonus), Posting(user.id, self.settings.daily_bonus)],
            reference=today.isoformat(),
        )

    # ------------------------------------------------------------ market lifecycle

    async def open_market(
        self,
        session: AsyncSession,
        *,
        title: str,
        outcomes: list[str],
        closes_at: datetime | None = None,
        rake_bp: int | None = None,
        meta: dict[str, object] | None = None,
    ) -> Market:
        if not 2 <= len(outcomes) <= self.settings.max_outcomes:
            raise InvalidRequest(f"a market needs 2-{self.settings.max_outcomes} outcomes")
        if len(set(outcomes)) != len(outcomes):
            raise InvalidRequest("outcomes must be unique")
        if closes_at is not None and closes_at <= datetime.now(UTC):
            raise InvalidRequest("closes_at must be in the future")
        m = Market(
            id=uuid.uuid4(),
            title=title,
            outcomes=outcomes,
            currency=self.settings.currency,
            state=MarketState.OPEN,
            rake_bp=self.settings.default_rake_bp if rake_bp is None else rake_bp,
            closes_at=closes_at,
            meta=meta or {},
        )
        session.add(m)
        await session.flush()
        await get_or_create_account(session, m.escrow_owner, AccountKind.ESCROW, m.currency)
        await system_accounts(session, m.currency)
        add_outbox(session, "market.opened", market_view(m, [0] * len(outcomes)))
        return m

    async def predict(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        market_id: uuid.UUID,
        outcome: int,
        stake: int,
        idempotency_key: str,
    ) -> tuple[Prediction, bool]:
        if not self.settings.min_stake <= stake <= self.settings.max_stake:
            raise InvalidRequest(f"stake must be between {self.settings.min_stake} and {self.settings.max_stake}")

        ledger_key = f"points.predict:{user_id}:{idempotency_key}"
        request_hash = fingerprint("points.predict", str(market_id), outcome, stake)
        existing = await find_transaction(session, ledger_key)
        if existing is not None:
            check_replay(existing, request_hash)
            return await self._by_tx(session, existing.id), False

        market = await self.get_market(session, market_id, lock="share")
        if market.state != MarketState.OPEN:
            raise InvalidTransition("market is not accepting predictions", state=str(market.state))
        if market.closes_at is not None and datetime.now(UTC) >= market.closes_at:
            raise InvalidTransition("market has passed its closing time", closes_at=market.closes_at.isoformat())
        if not 0 <= outcome < len(market.outcomes):
            raise InvalidRequest("unknown outcome", outcome=outcome)

        user = await get_account(session, user_id, AccountKind.USER, market.currency)
        escrow = await get_account(session, market.escrow_owner, AccountKind.ESCROW, market.currency)
        pred = Prediction(
            id=uuid.uuid4(),
            market_id=market.id,
            user_id=user_id,
            account_id=user.id,
            outcome=outcome,
            stake=stake,
            state=PredictionState.PLACED,
        )
        res = await post_transaction(
            session,
            idempotency_key=ledger_key,
            kind="points.predict",
            postings=[Posting(user.id, -stake), Posting(escrow.id, stake)],
            reference=str(pred.id),
            request_hash=request_hash,
            events=[OutboxMessage("prediction.placed", prediction_view(pred))],
        )
        if not res.created:
            return await self._by_tx(session, res.transaction.id), False
        pred.placed_tx_id = res.transaction.id
        session.add(pred)
        await session.flush()
        add_outbox(session, "market.pools", market_view(market, await self.pools(session, market)))
        return pred, True

    async def close_market(self, session: AsyncSession, market_id: uuid.UUID) -> Market:
        m = await self.get_market(session, market_id, lock="update")
        MARKET_SM.advance(m, MarketState.CLOSED)
        m.closed_at = datetime.now(UTC)
        add_outbox(session, "market.closed", market_view(m, await self.pools(session, m)))
        return m

    async def resolve_market(self, session: AsyncSession, market_id: uuid.UUID, winning_outcome: int) -> Market:
        m = await self.get_market(session, market_id, lock="update")
        MARKET_SM.ensure(m.state, MarketState.RESOLVED)
        if not 0 <= winning_outcome < len(m.outcomes):
            raise InvalidRequest("unknown outcome", outcome=winning_outcome)

        preds = [p for p in await self.predictions(session, m.id) if p.state == PredictionState.PLACED]
        escrow = await get_account(session, m.escrow_owner, AccountKind.ESCROW, m.currency)
        sys = await system_accounts(session, m.currency)
        await lock_accounts(session, [escrow.id, sys.operator.id, *(p.account_id for p in preds)])

        payouts = compute_payouts(preds, winning_outcome, m.rake_bp)
        if payouts is None:
            await self._refund_all(session, m, preds, escrow, reason="no_winner")
        else:
            for p in preds:
                share = payouts.shares.get(p.id)
                if share is None:
                    PREDICTION_SM.advance(p, PredictionState.LOST)
                    p.payout = 0
                    add_outbox(session, "prediction.settled", prediction_view(p))
                    continue
                PREDICTION_SM.advance(p, PredictionState.WON)
                p.payout = share
                if share > 0:
                    res = await post_transaction(
                        session,
                        idempotency_key=f"points.win:{p.id}",
                        kind="points.win",
                        postings=[Posting(escrow.id, -share), Posting(p.account_id, share)],
                        reference=str(p.id),
                        events=[OutboxMessage("prediction.settled", prediction_view(p))],
                    )
                    p.settle_tx_id = res.transaction.id
                else:
                    add_outbox(session, "prediction.settled", prediction_view(p))
            sink = payouts.rake + payouts.dust
            if sink:
                await post_transaction(
                    session,
                    idempotency_key=f"points.rake:{m.id}",
                    kind="points.rake",
                    postings=[Posting(escrow.id, -sink), Posting(sys.operator.id, sink)],
                    reference=str(m.id),
                )

        MARKET_SM.advance(m, MarketState.RESOLVED)
        m.resolved_outcome = winning_outcome
        m.resolved_at = datetime.now(UTC)
        add_outbox(session, "market.resolved", market_view(m))
        await session.flush()
        return m

    async def void_market(self, session: AsyncSession, market_id: uuid.UUID) -> Market:
        m = await self.get_market(session, market_id, lock="update")
        MARKET_SM.ensure(m.state, MarketState.VOID)
        preds = [p for p in await self.predictions(session, m.id) if p.state == PredictionState.PLACED]
        escrow = await get_account(session, m.escrow_owner, AccountKind.ESCROW, m.currency)
        await lock_accounts(session, [escrow.id, *(p.account_id for p in preds)])
        await self._refund_all(session, m, preds, escrow, reason="void")
        MARKET_SM.advance(m, MarketState.VOID)
        m.resolved_at = datetime.now(UTC)
        add_outbox(session, "market.voided", market_view(m))
        await session.flush()
        return m

    async def _refund_all(
        self, session: AsyncSession, m: Market, preds: list[Prediction], escrow: Account, *, reason: str
    ) -> None:
        for p in preds:
            PREDICTION_SM.advance(p, PredictionState.REFUNDED)
            p.payout = p.stake
            res = await post_transaction(
                session,
                idempotency_key=f"points.refund:{p.id}",
                kind="points.refund",
                postings=[Posting(escrow.id, -p.stake), Posting(p.account_id, p.stake)],
                reference=reason,
                events=[OutboxMessage("prediction.settled", prediction_view(p))],
            )
            p.settle_tx_id = res.transaction.id

    async def _by_tx(self, session: AsyncSession, tx_id: uuid.UUID) -> Prediction:
        p = (await session.execute(select(Prediction).where(Prediction.placed_tx_id == tx_id))).scalar_one_or_none()
        if p is None:  # pragma: no cover
            raise NotFound("prediction for transaction not found", transaction_id=str(tx_id))
        return p
