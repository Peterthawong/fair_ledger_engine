from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.auth import require_admin
from app.gateway.deps import EngineDep, IdempotencyKey, SettingsDep, TxDep, mark_replay
from app.gateway.schemas import AccountOut, AmountIn, DepositIn, ReconciliationOut, RoundOpenIn, RoundOut, TransactionOut
from app.ledger.models import AccountKind
from app.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.post("/deposits", response_model=TransactionOut)
async def deposit(
    body: DepositIn, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, response: Response
) -> TransactionOut:
    """Credit a user wallet from the outside world (e.g. after a payment provider webhook)."""
    currency = body.currency or settings.default_currency

    async def work(s: AsyncSession) -> TransactionOut:
        user = await get_or_create_account(s, body.user_id, AccountKind.USER, currency)
        sys = await system_accounts(s, currency)
        res = await post_transaction(
            s,
            idempotency_key=f"deposit:{key}",
            kind="deposit",
            postings=[Posting(sys.external.id, -body.amount), Posting(user.id, body.amount)],
            reference=body.reference,
        )
        return TransactionOut(
            transaction_id=res.transaction.id, kind=res.transaction.kind, created=res.created, balance=user.balance
        )

    out = await tx(work)
    mark_replay(response, out.created)
    return out


@router.post("/house/fund", response_model=TransactionOut)
async def fund_house(
    body: AmountIn, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, response: Response
) -> TransactionOut:
    currency = body.currency or settings.default_currency

    async def work(s: AsyncSession) -> TransactionOut:
        sys = await system_accounts(s, currency)
        res = await post_transaction(
            s,
            idempotency_key=f"house.fund:{key}",
            kind="house.fund",
            postings=[Posting(sys.external.id, -body.amount), Posting(sys.house.id, body.amount)],
            reference=body.reference,
        )
        return TransactionOut(
            transaction_id=res.transaction.id, kind=res.transaction.kind, created=res.created, balance=sys.house.balance
        )

    out = await tx(work)
    mark_replay(response, out.created)
    return out


@router.get("/system-accounts", response_model=list[AccountOut])
async def get_system_accounts(
    tx: TxDep, settings: SettingsDep, currency: Annotated[str | None, Query()] = None
) -> list[AccountOut]:
    async def work(s: AsyncSession) -> list[AccountOut]:
        sys = await system_accounts(s, currency or settings.default_currency)
        return [AccountOut.of(a) for a in (sys.house, sys.escrow, sys.external)]

    return await tx(work)


@router.get("/reconciliation", response_model=ReconciliationOut)
async def reconciliation(
    tx: TxDep, settings: SettingsDep, currency: Annotated[str | None, Query()] = None
) -> ReconciliationOut:
    async def work(s: AsyncSession) -> ReconciliationOut:
        r = await reconcile(s, currency or settings.default_currency)
        return ReconciliationOut(ok=r.ok, **r.__dict__)

    return await tx(work)


@router.post("/rounds", response_model=RoundOut)
async def open_round(body: RoundOpenIn, tx: TxDep, engine: EngineDep, settings: SettingsDep) -> RoundOut:
    async def work(s: AsyncSession) -> RoundOut:
        return RoundOut.of(await engine.open_round(s, currency=body.currency or settings.default_currency, game=body.game))

    return await tx(work)


@router.post("/rounds/{round_id}/lock", response_model=RoundOut)
async def lock_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    async def work(s: AsyncSession) -> RoundOut:
        return RoundOut.of(await engine.lock_round(s, round_id))

    return await tx(work)


@router.post("/rounds/{round_id}/settle", response_model=RoundOut)
async def settle_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    async def work(s: AsyncSession) -> RoundOut:
        return RoundOut.of(await engine.settle_round(s, round_id))

    return await tx(work)


@router.post("/rounds/{round_id}/cancel", response_model=RoundOut)
async def cancel_round(round_id: uuid.UUID, tx: TxDep, engine: EngineDep) -> RoundOut:
    async def work(s: AsyncSession) -> RoundOut:
        return RoundOut.of(await engine.cancel_round(s, round_id))

    return await tx(work)
