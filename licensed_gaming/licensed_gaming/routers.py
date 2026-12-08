from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.gateway.auth import CurrentUser, require_admin
from ledger_core.gateway.deps import IdempotencyKey, SettingsDep, TxDep, mark_replay

from .compliance import ComplianceService
from .engine import GameEngine
from .schemas import AdminProfileIn, BetIn, BetOut, LimitsIn, ProfileOut, RoundOpenIn, RoundOut, SelfExcludeIn


def get_engine(request: Request) -> GameEngine:
    return request.app.state.gaming_engine


def get_compliance(request: Request) -> ComplianceService:
    return request.app.state.gaming_compliance


EngineDep = Annotated[GameEngine, Depends(get_engine)]
ComplianceDep = Annotated[ComplianceService, Depends(get_compliance)]

# ---------------------------------------------------------------- player: rounds & bets

rounds = APIRouter(prefix="/v1/rounds", tags=["gaming: rounds"])


@rounds.get("/{round_id}", response_model=RoundOut)
async def get_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    return await tx(lambda s: _round_out(engine.get_round(s, round_id)))


@rounds.get("/{round_id}/verify")
async def verify_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> dict[str, Any]:
    """Everything needed to independently recompute the result (seed revealed only after settle)."""
    return await tx(lambda s: engine.verify_round(s, round_id))


@rounds.post("/{round_id}/bets", response_model=BetOut)
async def place_bet(
    round_id: uuid.UUID,
    body: BetIn,
    user: CurrentUser,
    key: IdempotencyKey,
    tx: TxDep,
    engine: EngineDep,
    compliance: ComplianceDep,
    request: Request,
    response: Response,
) -> BetOut:
    country = request.headers.get(compliance.settings.country_header)

    async def work(s: AsyncSession) -> tuple[BetOut, bool]:
        bet, created = await engine.place_bet(
            s,
            user_id=user,
            round_id=round_id,
            stake=body.stake,
            target=body.target,
            client_seed=body.client_seed,
            idempotency_key=key,
            guard=lambda sess: compliance.check_bet(sess, user, body.stake, country),
        )
        return BetOut.of(bet), created

    out, created = await tx(work)
    mark_replay(response, created)
    return out


@rounds.get("/{round_id}/bets/me", response_model=list[BetOut])
async def my_bets(round_id: uuid.UUID, user: CurrentUser, tx: TxDep, engine: EngineDep) -> list[BetOut]:
    async def work(s: AsyncSession) -> list[BetOut]:
        return [BetOut.of(b) for b in await engine.round_bets(s, round_id, user_id=user)]

    return await tx(work)


# ---------------------------------------------------------------- player: responsible gaming

player = APIRouter(prefix="/v1/gaming/me", tags=["gaming: responsible gaming"])


@player.get("", response_model=ProfileOut)
async def my_profile(user: CurrentUser, tx: TxDep, compliance: ComplianceDep) -> ProfileOut:
    return await tx(lambda s: _profile_out(compliance.get_profile(s, user)))


@player.put("/limits", response_model=ProfileOut)
async def set_my_limits(body: LimitsIn, user: CurrentUser, tx: TxDep, compliance: ComplianceDep) -> ProfileOut:
    """Lower (or first set) personal limits. Raising a limit requires the operator."""
    changes = body.model_dump(exclude_unset=True)
    return await tx(lambda s: _profile_out(compliance.set_player_limits(s, user, changes)))


@player.post("/self-exclude", response_model=ProfileOut)
async def self_exclude(body: SelfExcludeIn, user: CurrentUser, tx: TxDep, compliance: ComplianceDep) -> ProfileOut:
    return await tx(lambda s: _profile_out(compliance.self_exclude(s, user, body.days)))


# ---------------------------------------------------------------- operator

admin = APIRouter(prefix="/v1/admin", tags=["gaming: admin"], dependencies=[Depends(require_admin)])


@admin.post("/rounds", response_model=RoundOut)
async def open_round(body: RoundOpenIn, tx: TxDep, engine: EngineDep, settings: SettingsDep) -> RoundOut:
    currency = body.currency or settings.default_currency
    return await tx(lambda s: _round_out(engine.open_round(s, currency=currency, game=body.game)))


@admin.post("/rounds/{round_id}/lock", response_model=RoundOut)
async def lock_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    return await tx(lambda s: _round_out(engine.lock_round(s, round_id)))


@admin.post("/rounds/{round_id}/settle", response_model=RoundOut)
async def settle_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    return await tx(lambda s: _round_out(engine.settle_round(s, round_id)))


@admin.post("/rounds/{round_id}/cancel", response_model=RoundOut)
async def cancel_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    return await tx(lambda s: _round_out(engine.cancel_round(s, round_id)))


@admin.put("/gaming/players/{user_id}", response_model=ProfileOut)
async def admin_update_player(
    user_id: str, body: AdminProfileIn, tx: TxDep, compliance: ComplianceDep
) -> ProfileOut:
    """KYC result, KYC country and limit changes (including raising limits) by the operator."""
    fields = body.model_dump(exclude_unset=True)
    return await tx(lambda s: _profile_out(compliance.admin_update(s, user_id, fields)))


async def _round_out(coro) -> RoundOut:  # type: ignore[no-untyped-def]
    return RoundOut.of(await coro)


async def _profile_out(coro) -> ProfileOut:  # type: ignore[no-untyped-def]
    return ProfileOut.of(await coro)


ROUTERS = (rounds, player, admin)
