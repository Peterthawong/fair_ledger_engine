from __future__ import annotations

import uuid
from datetime import datetime
from importlib import resources
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.gateway.auth import CurrentUser, require_admin
from ledger_core.gateway.deps import IdempotencyKey, TxDep, mark_replay
from ledger_core.gateway.schemas import TransactionOut

from .models import Market, MarketState, Prediction
from .service import PointsService


def get_points(request: Request) -> PointsService:
    return request.app.state.points


PointsDep = Annotated[PointsService, Depends(get_points)]


# ---------------------------------------------------------------- schemas


class MarketIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    outcomes: list[str] = Field(min_length=2)
    closes_at: datetime | None = None
    rake_bp: int | None = Field(default=None, ge=0, lt=10_000)
    meta: dict[str, object] = Field(default_factory=dict)


class MarketOut(BaseModel):
    id: uuid.UUID
    title: str
    outcomes: list[str]
    currency: str
    state: str
    rake_bp: int
    resolved_outcome: int | None
    closes_at: datetime | None
    pools: list[int] | None = None
    # pool-implied payout per 1 point staked on each outcome (None if nobody picked it yet)
    implied_multiplier: list[float | None] | None = None
    meta: dict[str, object] = {}

    @classmethod
    def of(cls, m: Market, pools: list[int] | None = None) -> "MarketOut":
        implied = None
        if pools is not None:
            total = sum(pools) * (10_000 - m.rake_bp) / 10_000
            implied = [round(total / p, 4) if p else None for p in pools]
        return cls(
            id=m.id,
            title=m.title,
            outcomes=m.outcomes,
            currency=m.currency,
            state=str(m.state),
            rake_bp=m.rake_bp,
            resolved_outcome=m.resolved_outcome,
            closes_at=m.closes_at,
            pools=pools,
            implied_multiplier=implied,
            meta=m.meta or {},
        )


class PredictIn(BaseModel):
    outcome: int = Field(ge=0)
    stake: int = Field(gt=0)


class PredictionOut(BaseModel):
    id: uuid.UUID
    market_id: uuid.UUID
    outcome: int
    stake: int
    payout: int | None
    state: str

    @classmethod
    def of(cls, p: Prediction) -> "PredictionOut":
        return cls(id=p.id, market_id=p.market_id, outcome=p.outcome, stake=p.stake, payout=p.payout, state=str(p.state))


class MyPredictionOut(PredictionOut):
    market_title: str
    outcome_label: str
    market_state: str
    resolved_outcome: int | None


class ResolveIn(BaseModel):
    winning_outcome: int = Field(ge=0)


class LeaderboardRow(BaseModel):
    user_id: str
    balance: int


# ---------------------------------------------------------------- player

markets = APIRouter(prefix="/v1/markets", tags=["points: markets"])


@markets.get("", response_model=list[MarketOut])
async def list_markets(
    tx: TxDep,
    points: PointsDep,
    state: Annotated[list[MarketState] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[MarketOut]:
    """Markets with live pools. Filter with ``?state=open&state=closed``."""

    async def work(s: AsyncSession) -> list[MarketOut]:
        ms = await points.list_markets(s, states=state, limit=limit)
        pools = await points.pools_for(s, ms)
        return [MarketOut.of(m, pools[m.id]) for m in ms]

    return await tx(work)


@markets.get("/{market_id}", response_model=MarketOut)
async def get_market(market_id: uuid.UUID, tx: TxDep, points: PointsDep) -> MarketOut:
    async def work(s: AsyncSession) -> MarketOut:
        m = await points.get_market(s, market_id)
        return MarketOut.of(m, await points.pools(s, m))

    return await tx(work)


@markets.post("/{market_id}/predictions", response_model=PredictionOut)
async def predict(
    market_id: uuid.UUID,
    body: PredictIn,
    user: CurrentUser,
    key: IdempotencyKey,
    tx: TxDep,
    points: PointsDep,
    response: Response,
) -> PredictionOut:
    async def work(s: AsyncSession) -> tuple[PredictionOut, bool]:
        p, created = await points.predict(
            s, user_id=user, market_id=market_id, outcome=body.outcome, stake=body.stake, idempotency_key=key
        )
        return PredictionOut.of(p), created

    out, created = await tx(work)
    mark_replay(response, created)
    return out


@markets.get("/{market_id}/predictions/me", response_model=list[PredictionOut])
async def my_predictions(market_id: uuid.UUID, user: CurrentUser, tx: TxDep, points: PointsDep) -> list[PredictionOut]:
    async def work(s: AsyncSession) -> list[PredictionOut]:
        return [PredictionOut.of(p) for p in await points.predictions(s, market_id, user_id=user)]

    return await tx(work)


player = APIRouter(prefix="/v1/points", tags=["points: player"])


@player.post("/daily-bonus", response_model=TransactionOut)
async def daily_bonus(user: CurrentUser, tx: TxDep, points: PointsDep, response: Response) -> TransactionOut:
    async def work(s: AsyncSession) -> TransactionOut:
        res = await points.claim_daily_bonus(s, user)
        return TransactionOut(transaction_id=res.transaction.id, kind=res.transaction.kind, created=res.created)

    out = await tx(work)
    mark_replay(response, out.created)
    return out


@player.get("/me/predictions", response_model=list[MyPredictionOut])
async def my_recent_predictions(
    user: CurrentUser, tx: TxDep, points: PointsDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[MyPredictionOut]:
    async def work(s: AsyncSession) -> list[MyPredictionOut]:
        return [
            MyPredictionOut(
                **PredictionOut.of(p).model_dump(),
                market_title=m.title,
                outcome_label=m.outcomes[p.outcome],
                market_state=str(m.state),
                resolved_outcome=m.resolved_outcome,
            )
            for p, m in await points.user_predictions(s, user, limit=limit)
        ]

    return await tx(work)


@player.get("/leaderboard", response_model=list[LeaderboardRow])
async def leaderboard(
    tx: TxDep, points: PointsDep, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[LeaderboardRow]:
    async def work(s: AsyncSession) -> list[LeaderboardRow]:
        return [LeaderboardRow(user_id=u, balance=b) for u, b in await points.leaderboard(s, limit)]

    return await tx(work)


# ---------------------------------------------------------------- operator

admin = APIRouter(prefix="/v1/admin/markets", tags=["points: admin"], dependencies=[Depends(require_admin)])


@admin.post("", response_model=MarketOut)
async def open_market(body: MarketIn, tx: TxDep, points: PointsDep) -> MarketOut:
    async def work(s: AsyncSession) -> MarketOut:
        m = await points.open_market(
            s, title=body.title, outcomes=body.outcomes, closes_at=body.closes_at, rake_bp=body.rake_bp, meta=body.meta
        )
        return MarketOut.of(m, [0] * len(m.outcomes))

    return await tx(work)


@admin.post("/{market_id}/close", response_model=MarketOut)
async def close_market(market_id: uuid.UUID, tx: TxDep, points: PointsDep) -> MarketOut:
    async def work(s: AsyncSession) -> MarketOut:
        m = await points.close_market(s, market_id)
        return MarketOut.of(m, await points.pools(s, m))

    return await tx(work)


@admin.post("/{market_id}/resolve", response_model=MarketOut)
async def resolve_market(market_id: uuid.UUID, body: ResolveIn, tx: TxDep, points: PointsDep) -> MarketOut:
    async def work(s: AsyncSession) -> MarketOut:
        return MarketOut.of(await points.resolve_market(s, market_id, body.winning_outcome))

    return await tx(work)


@admin.post("/{market_id}/void", response_model=MarketOut)
async def void_market(market_id: uuid.UUID, tx: TxDep, points: PointsDep) -> MarketOut:
    async def work(s: AsyncSession) -> MarketOut:
        return MarketOut.of(await points.void_market(s, market_id))

    return await tx(work)


# ---------------------------------------------------------------- fan-facing page

page = APIRouter(tags=["points: page"])
_PLAY_HTML = resources.files("points_predict").joinpath("static/play.html").read_text(encoding="utf-8")


@page.get("/play", include_in_schema=False)
async def play() -> HTMLResponse:
    """Fan-facing prediction page. Talks to this server's API with the player's bearer token."""
    return HTMLResponse(
        _PLAY_HTML,
        headers={
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; script-src 'self' 'unsafe-inline'; frame-ancestors 'self'",
            "Cache-Control": "no-cache",
            "Referrer-Policy": "no-referrer",
        },
    )


ROUTERS = (markets, player, admin, page)
