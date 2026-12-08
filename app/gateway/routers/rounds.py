from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.auth import CurrentUser
from app.gateway.deps import EngineDep, IdempotencyKey, TxDep, mark_replay
from app.gateway.schemas import BetIn, BetOut, RoundOut

router = APIRouter(prefix="/v1/rounds", tags=["rounds"])


@router.get("/{round_id}", response_model=RoundOut)
async def get_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    async def work(s: AsyncSession) -> RoundOut:
        return RoundOut.of(await engine.get_round(s, round_id))

    return await tx(work)


@router.get("/{round_id}/verify")
async def verify_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> dict[str, Any]:
    """Everything needed to independently recompute the result (seed revealed only after settle)."""

    async def work(s: AsyncSession) -> dict[str, Any]:
        return await engine.verify_round(s, round_id)

    return await tx(work)


@router.post("/{round_id}/bets", response_model=BetOut)
async def place_bet(
    round_id: uuid.UUID,
    body: BetIn,
    user: CurrentUser,
    key: IdempotencyKey,
    tx: TxDep,
    engine: EngineDep,
    response: Response,
) -> BetOut:
    async def work(s: AsyncSession) -> tuple[BetOut, bool]:
        bet, created = await engine.place_bet(
            s,
            user_id=user,
            round_id=round_id,
            stake=body.stake,
            target=body.target,
            client_seed=body.client_seed,
            idempotency_key=key,
        )
        return BetOut.of(bet), created

    out, created = await tx(work)
    mark_replay(response, created)
    return out


@router.get("/{round_id}/bets/me", response_model=list[BetOut])
async def my_bets(round_id: uuid.UUID, user: CurrentUser, tx: TxDep, engine: EngineDep) -> list[BetOut]:
    async def work(s: AsyncSession) -> list[BetOut]:
        return [BetOut.of(b) for b in await engine.round_bets(s, round_id, user_id=user)]

    return await tx(work)
