from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.gateway.auth import AdminTenant, issue_token, require_admin
from ledger_core.gateway.deps import IdempotencyKey, SettingsDep, TxDep, mark_replay
from ledger_core.gateway.routers.stream import sse_response
from ledger_core.gateway.schemas import (
    AccountOut,
    AmountIn,
    DepositIn,
    EntryOut,
    ReconciliationOut,
    TransactionOut,
    UserId,
)
from ledger_core.ledger.errors import NotFound
from ledger_core.ledger.models import Account, AccountKind
from ledger_core.ledger.service import (
    Posting,
    get_or_create_account,
    list_entries,
    post_transaction,
    reconcile,
    system_accounts,
)

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.post("/deposits", response_model=TransactionOut)
async def deposit(
    body: DepositIn, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, request: Request, response: Response
) -> TransactionOut:
    """Credit a user wallet from the outside world (e.g. after a payment-provider webhook).

    Modules can veto deposits via deposit guards (e.g. responsible-gaming deposit limits).
    """
    currency = body.currency or settings.default_currency
    guards = getattr(request.app.state, "deposit_guards", ())

    async def work(s: AsyncSession) -> TransactionOut:
        user = await get_or_create_account(s, body.user_id, AccountKind.USER, currency)
        for guard in guards:
            await guard(s, body.user_id, body.amount, currency)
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


@router.post("/operator/fund", response_model=TransactionOut)
async def fund_operator(
    body: AmountIn, key: IdempotencyKey, tx: TxDep, settings: SettingsDep, response: Response
) -> TransactionOut:
    currency = body.currency or settings.default_currency

    async def work(s: AsyncSession) -> TransactionOut:
        sys = await system_accounts(s, currency)
        res = await post_transaction(
            s,
            idempotency_key=f"operator.fund:{key}",
            kind="operator.fund",
            postings=[Posting(sys.external.id, -body.amount), Posting(sys.operator.id, body.amount)],
            reference=body.reference,
        )
        return TransactionOut(
            transaction_id=res.transaction.id,
            kind=res.transaction.kind,
            created=res.created,
            balance=sys.operator.balance,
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
        return [AccountOut.of(a) for a in (sys.operator, sys.escrow, sys.external)]

    return await tx(work)


@router.get("/reconciliation", response_model=ReconciliationOut)
async def reconciliation(
    tx: TxDep, settings: SettingsDep, currency: Annotated[str | None, Query()] = None
) -> ReconciliationOut:
    async def work(s: AsyncSession) -> ReconciliationOut:
        r = await reconcile(s, currency or settings.default_currency)
        return ReconciliationOut(ok=r.ok, **r.__dict__)

    return await tx(work)


# ---------------------------------------------------------------- admin console support


class WhoAmI(BaseModel):
    tenant: str
    modules: list[str]
    default_currency: str
    multi_tenant: bool


@router.get("/whoami", response_model=WhoAmI)
async def whoami(tenant: AdminTenant, request: Request, settings: SettingsDep) -> WhoAmI:
    return WhoAmI(
        tenant=tenant,
        modules=request.app.state.modules,
        default_currency=settings.default_currency,
        multi_tenant=settings.multi_tenant,
    )


@router.get("/accounts", response_model=list[AccountOut])
async def search_accounts(
    tx: TxDep,
    owner_id: Annotated[str | None, Query(max_length=64)] = None,
    kind: Annotated[str | None, Query(max_length=32)] = None,
    currency: Annotated[str | None, Query(max_length=8)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AccountOut]:
    async def work(s: AsyncSession) -> list[AccountOut]:
        stmt = select(Account)
        if owner_id:
            stmt = stmt.where(Account.owner_id.ilike(f"{owner_id}%"))
        if kind:
            stmt = stmt.where(Account.kind == kind)
        if currency:
            stmt = stmt.where(Account.currency == currency)
        rows = (await s.execute(stmt.order_by(Account.owner_id, Account.currency).limit(limit))).scalars().all()
        return [AccountOut.of(a) for a in rows]

    return await tx(work)


@router.get("/accounts/{account_id}/entries", response_model=list[EntryOut])
async def account_entries(
    account_id: uuid.UUID,
    tx: TxDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    before_id: Annotated[int | None, Query()] = None,
) -> list[EntryOut]:
    async def work(s: AsyncSession) -> list[EntryOut]:
        if (await s.execute(select(Account.id).where(Account.id == account_id))).scalar_one_or_none() is None:
            raise NotFound("account not found", account_id=str(account_id))
        return [EntryOut.model_validate(e) for e in await list_entries(s, account_id, limit=limit, before_id=before_id)]

    return await tx(work)


class TokenIn(BaseModel):
    user_id: str = UserId


class TokenOut(BaseModel):
    user_id: str
    token: str


@router.post("/tokens", response_model=TokenOut)
async def mint_token(body: TokenIn, tenant: AdminTenant, request: Request) -> TokenOut:
    """Mint a bearer token for one of this tenant's users (for backends that don't sign their own)."""
    info = await request.app.state.tenants.get(tenant)
    return TokenOut(user_id=body.user_id, token=issue_token(body.user_id, info.token_secret, tenant))


@router.get("/stream")
async def admin_stream(
    tenant: AdminTenant, request: Request, topics: Annotated[str | None, Query()] = None
) -> StreamingResponse:
    """Every event of this tenant, private ones included (for the admin console's live feed)."""
    return sse_response(request, tenant=tenant, user=None, topics=topics, admin=True)
