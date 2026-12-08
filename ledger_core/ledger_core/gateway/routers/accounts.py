from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.gateway.auth import CurrentUser
from ledger_core.gateway.deps import IdempotencyKey, SettingsDep, TxDep, mark_replay
from ledger_core.gateway.schemas import AccountCreate, AccountOut, AmountIn, EntryOut, TransactionOut, TransferIn
from ledger_core.ledger.errors import InvalidRequest
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import (
    Posting,
    get_account,
    get_or_create_account,
    list_entries,
    post_transaction,
    system_accounts,
)

router = APIRouter(prefix="/v1", tags=["accounts"])


@router.post("/accounts", response_model=AccountOut)
async def create_account(body: AccountCreate, user: CurrentUser, tx: TxDep, settings: SettingsDep) -> AccountOut:
    currency = body.currency or settings.default_currency

    async def work(s: AsyncSession) -> AccountOut:
        return AccountOut.of(await get_or_create_account(s, user, AccountKind.USER, currency))

    return await tx(work)


@router.get("/accounts/me", response_model=AccountOut)
async def my_account(
    user: CurrentUser, tx: TxDep, settings: SettingsDep, currency: Annotated[str | None, Query()] = None
) -> AccountOut:
    async def work(s: AsyncSession) -> AccountOut:
        return AccountOut.of(await get_account(s, user, AccountKind.USER, currency or settings.default_currency))

    return await tx(work)


@router.get("/accounts/me/entries", response_model=list[EntryOut])
async def my_entries(
    user: CurrentUser,
    tx: TxDep,
    settings: SettingsDep,
    currency: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    before_id: Annotated[int | None, Query()] = None,
) -> list[EntryOut]:
    async def work(s: AsyncSession) -> list[EntryOut]:
        acct = await get_account(s, user, AccountKind.USER, currency or settings.default_currency)
        return [EntryOut.model_validate(e) for e in await list_entries(s, acct.id, limit=limit, before_id=before_id)]

    return await tx(work)


@router.post("/withdrawals", response_model=TransactionOut)
async def withdraw(
    body: AmountIn, user: CurrentUser, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, response: Response
) -> TransactionOut:
    currency = body.currency or settings.default_currency
    if currency in settings.non_cashable_currencies:
        raise InvalidRequest(f"{currency} cannot be withdrawn", currency=currency)

    async def work(s: AsyncSession) -> TransactionOut:
        acct = await get_account(s, user, AccountKind.USER, currency)
        sys = await system_accounts(s, currency)
        res = await post_transaction(
            s,
            idempotency_key=f"withdraw:{user}:{key}",
            kind="withdrawal",
            postings=[Posting(acct.id, -body.amount), Posting(sys.external.id, body.amount)],
            reference=body.reference,
        )
        return TransactionOut(
            transaction_id=res.transaction.id, kind=res.transaction.kind, created=res.created, balance=acct.balance
        )

    out = await tx(work)
    mark_replay(response, out.created)
    return out


@router.post("/transfers", response_model=TransactionOut)
async def transfer(
    body: TransferIn, user: CurrentUser, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, response: Response
) -> TransactionOut:
    if body.to_user_id == user:
        raise InvalidRequest("cannot transfer to yourself")
    currency = body.currency or settings.default_currency
    if currency in settings.non_transferable_currencies:
        raise InvalidRequest(f"{currency} cannot be transferred between users", currency=currency)

    async def work(s: AsyncSession) -> TransactionOut:
        src = await get_account(s, user, AccountKind.USER, currency)
        dst = await get_account(s, body.to_user_id, AccountKind.USER, currency)
        res = await post_transaction(
            s,
            idempotency_key=f"transfer:{user}:{key}",
            kind="transfer",
            postings=[Posting(src.id, -body.amount), Posting(dst.id, body.amount)],
            reference=body.reference,
        )
        return TransactionOut(
            transaction_id=res.transaction.id, kind=res.transaction.kind, created=res.created, balance=src.balance
        )

    out = await tx(work)
    mark_replay(response, out.created)
    return out
