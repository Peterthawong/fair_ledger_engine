from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.gateway.auth import require_admin
from ledger_core.gateway.deps import IdempotencyKey, SettingsDep, TxDep, mark_replay
from ledger_core.gateway.schemas import AccountOut, AmountIn, DepositIn, ReconciliationOut, TransactionOut
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import Posting, get_or_create_account, post_transaction, reconcile, system_accounts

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
