"""Game engine: round lifecycle + money flow, all expressed as balanced ledger postings.

Money flow per bet (``reserve = potential_payout - stake``):

  place   user  -stake      operator -reserve     escrow +potential
  win     escrow -potential user     +potential
  lose    escrow -potential operator +potential
  refund  escrow -potential user     +stake       operator +reserve

Because the full potential payout is moved into escrow when the bet is placed, settlement can
never fail for lack of operator funds, and the escrow balance always equals the sum of
``potential_payout`` over open bets.

Lock order (to avoid deadlocks): round row first, then account rows in ascending id order.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.ledger.errors import InvalidRequest, InvalidTransition, NotFound
from ledger_core.ledger.models import AccountKind
from ledger_core.ledger.service import (
    OutboxMessage,
    Posting,
    add_outbox,
    check_replay,
    find_transaction,
    fingerprint,
    get_account,
    lock_accounts,
    post_transaction,
    system_accounts,
)

from . import dice, rng
from .models import BET_SM, ROUND_SM, Bet, BetState, Round, RoundState

CLIENT_SEED_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


@dataclass(frozen=True)
class EngineConfig:
    house_edge_bp: int = 100
    min_stake: int = 1
    max_stake: int = 10_000_000


def round_public_view(r: Round) -> dict[str, object]:
    return {
        "round_id": str(r.id),
        "game": r.game,
        "currency": r.currency,
        "state": str(r.state),
        "server_seed_hash": r.server_seed_hash,
        "client_seed": r.client_seed,
        "nonce": r.nonce,
        "result": r.result,
        "server_seed": r.server_seed if r.is_revealed else None,
    }


def bet_view(b: Bet) -> dict[str, object]:
    return {
        "bet_id": str(b.id),
        "round_id": str(b.round_id),
        "user_id": b.user_id,
        "stake": b.stake,
        "target": b.target,
        "multiplier_bp": b.multiplier_bp,
        "potential_payout": b.potential_payout,
        "payout": b.payout,
        "state": str(b.state),
        "audience": [b.user_id],
    }


class GameEngine:
    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()

    # ------------------------------------------------------------ reads

    async def get_round(self, session: AsyncSession, round_id: uuid.UUID, *, lock: str | None = None) -> Round:
        stmt = select(Round).where(Round.id == round_id).execution_options(populate_existing=True)
        if lock == "update":
            stmt = stmt.with_for_update()
        elif lock == "share":
            stmt = stmt.with_for_update(read=True)
        r = (await session.execute(stmt)).scalar_one_or_none()
        if r is None:
            raise NotFound("round not found", round_id=str(round_id))
        return r

    async def round_bets(self, session: AsyncSession, round_id: uuid.UUID, *, user_id: str | None = None) -> list[Bet]:
        stmt = select(Bet).where(Bet.round_id == round_id)
        if user_id is not None:
            stmt = stmt.where(Bet.user_id == user_id)
        stmt = stmt.order_by(Bet.created_at, Bet.id)
        return list((await session.execute(stmt)).scalars().all())

    # ------------------------------------------------------------ lifecycle

    async def open_round(self, session: AsyncSession, *, currency: str, game: str = "dice") -> Round:
        if game != "dice":
            raise InvalidRequest("unsupported game", game=game)
        await system_accounts(session, currency)
        seed = rng.new_server_seed()
        r = Round(
            id=uuid.uuid4(),
            game=game,
            currency=currency,
            state=RoundState.OPEN,
            server_seed=seed,
            server_seed_hash=rng.commit(seed),
            nonce=0,
        )
        session.add(r)
        add_outbox(session, "round.opened", round_public_view(r))
        await session.flush()
        return r

    async def place_bet(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        round_id: uuid.UUID,
        stake: int,
        target: int,
        client_seed: str,
        idempotency_key: str,
        guard: Callable[[AsyncSession], Awaitable[None]] | None = None,
    ) -> tuple[Bet, bool]:
        """Returns ``(bet, created)``. Replaying the same key returns the original bet.

        ``guard`` (e.g. compliance checks) runs after the replay check, so a retry of an already
        accepted bet is answered even if the player has since become ineligible.
        """
        if not self.config.min_stake <= stake <= self.config.max_stake:
            raise InvalidRequest(
                f"stake must be between {self.config.min_stake} and {self.config.max_stake}", stake=stake
            )
        dice.validate_target(target)
        if not CLIENT_SEED_RE.match(client_seed):
            raise InvalidRequest("client_seed must be 1-64 chars of [A-Za-z0-9_-]")

        ledger_key = f"bet:{user_id}:{idempotency_key}"
        request_hash = fingerprint("bet.place", str(round_id), stake, target, client_seed)

        # Replays are answered before state checks, so a retry after the round locked still
        # returns the original bet instead of "betting closed".
        existing = await find_transaction(session, ledger_key)
        if existing is not None:
            check_replay(existing, request_hash)
            return await self._bet_by_tx(session, existing.id), False

        if guard is not None:
            await guard(session)
        rnd = await self.get_round(session, round_id, lock="share")  # blocks lock_round until we commit
        if rnd.state is not RoundState.OPEN:
            raise InvalidTransition("round is not accepting bets", state=str(rnd.state))

        user_acct = await get_account(session, user_id, AccountKind.USER, rnd.currency)
        sys = await system_accounts(session, rnd.currency)
        mult = dice.multiplier_bp(target, self.config.house_edge_bp)
        potential = dice.payout_for(stake, mult)
        reserve = potential - stake

        postings = [Posting(user_acct.id, -stake), Posting(sys.escrow.id, potential)]
        if reserve:
            postings.append(Posting(sys.operator.id, -reserve))

        bet = Bet(
            id=uuid.uuid4(),
            round_id=rnd.id,
            user_id=user_id,
            account_id=user_acct.id,
            stake=stake,
            target=target,
            multiplier_bp=mult,
            potential_payout=potential,
            client_seed=client_seed,
            state=BetState.PLACED,
        )
        result = await post_transaction(
            session,
            idempotency_key=ledger_key,
            kind="bet.place",
            postings=postings,
            reference=str(bet.id),
            request_hash=request_hash,
            events=[OutboxMessage("bet.placed", bet_view(bet))],
        )
        if not result.created:  # lost a race with an identical concurrent request
            return await self._bet_by_tx(session, result.transaction.id), False
        bet.placed_tx_id = result.transaction.id
        session.add(bet)
        await session.flush()
        return bet, True

    async def lock_round(self, session: AsyncSession, round_id: uuid.UUID) -> Round:
        rnd = await self.get_round(session, round_id, lock="update")
        ROUND_SM.advance(rnd, RoundState.LOCKED)
        bets = await self.round_bets(session, rnd.id)
        rnd.client_seed = rng.combine_client_seeds(rnd.id, [b.client_seed for b in bets])
        rnd.locked_at = datetime.now(UTC)
        add_outbox(session, "round.locked", {**round_public_view(rnd), "bet_count": len(bets)})
        await session.flush()
        return rnd

    async def settle_round(self, session: AsyncSession, round_id: uuid.UUID) -> Round:
        rnd = await self.get_round(session, round_id, lock="update")
        ROUND_SM.ensure(rnd.state, RoundState.SETTLED)
        assert rnd.client_seed is not None
        rnd.result = rng.roll(rnd.server_seed, rnd.client_seed, rnd.nonce)

        bets = [b for b in await self.round_bets(session, rnd.id) if b.state is BetState.PLACED]
        sys = await system_accounts(session, rnd.currency)
        await lock_accounts(session, [sys.escrow.id, sys.operator.id, *(b.account_id for b in bets)])

        for bet in bets:
            won = dice.is_win(rnd.result, bet.target)
            credit = bet.account_id if won else sys.operator.id
            BET_SM.advance(bet, BetState.WON if won else BetState.LOST)
            bet.payout = bet.potential_payout if won else 0
            res = await post_transaction(
                session,
                idempotency_key=f"bet.settle:{bet.id}",
                kind="bet.settle",
                postings=[Posting(sys.escrow.id, -bet.potential_payout), Posting(credit, bet.potential_payout)],
                reference=str(bet.id),
                events=[OutboxMessage("bet.settled", {**bet_view(bet), "result": rnd.result})],
            )
            bet.settle_tx_id = res.transaction.id

        ROUND_SM.advance(rnd, RoundState.SETTLED)
        rnd.settled_at = datetime.now(UTC)
        add_outbox(session, "round.settled", {**round_public_view(rnd), "bet_count": len(bets)})
        await session.flush()
        return rnd

    async def cancel_round(self, session: AsyncSession, round_id: uuid.UUID) -> Round:
        rnd = await self.get_round(session, round_id, lock="update")
        ROUND_SM.ensure(rnd.state, RoundState.CANCELLED)
        bets = [b for b in await self.round_bets(session, rnd.id) if b.state is BetState.PLACED]
        sys = await system_accounts(session, rnd.currency)
        await lock_accounts(session, [sys.escrow.id, sys.operator.id, *(b.account_id for b in bets)])

        for bet in bets:
            reserve = bet.potential_payout - bet.stake
            postings = [Posting(sys.escrow.id, -bet.potential_payout), Posting(bet.account_id, bet.stake)]
            if reserve:
                postings.append(Posting(sys.operator.id, reserve))
            BET_SM.advance(bet, BetState.REFUNDED)
            bet.payout = bet.stake
            res = await post_transaction(
                session,
                idempotency_key=f"bet.refund:{bet.id}",
                kind="bet.refund",
                postings=postings,
                reference=str(bet.id),
                events=[OutboxMessage("bet.refunded", bet_view(bet))],
            )
            bet.settle_tx_id = res.transaction.id

        ROUND_SM.advance(rnd, RoundState.CANCELLED)
        rnd.settled_at = datetime.now(UTC)
        add_outbox(session, "round.cancelled", {**round_public_view(rnd), "bet_count": len(bets)})
        await session.flush()
        return rnd

    async def verify_round(self, session: AsyncSession, round_id: uuid.UUID) -> dict[str, object]:
        rnd = await self.get_round(session, round_id)
        bets = await self.round_bets(session, rnd.id)
        out: dict[str, object] = {
            **round_public_view(rnd),
            "bet_client_seeds": [b.client_seed for b in bets] if rnd.client_seed else None,
            "verified": None,
        }
        if rnd.state is RoundState.SETTLED and rnd.result is not None and rnd.client_seed:
            v = rng.verify(
                server_seed=rnd.server_seed,
                server_seed_hash=rnd.server_seed_hash,
                client_seed=rnd.client_seed,
                nonce=rnd.nonce,
                result=rnd.result,
                round_id=rnd.id,
                bet_client_seeds=[b.client_seed for b in bets],
            )
            out["verified"] = {
                "commitment_ok": v.commitment_ok,
                "client_seed_ok": v.client_seed_ok,
                "result_ok": v.result_ok,
                "recomputed_result": v.recomputed_result,
            }
        return out

    async def _bet_by_tx(self, session: AsyncSession, tx_id: uuid.UUID) -> Bet:
        bet = (await session.execute(select(Bet).where(Bet.placed_tx_id == tx_id))).scalar_one_or_none()
        if bet is None:  # pragma: no cover - would indicate a broken invariant
            raise NotFound("bet for transaction not found", transaction_id=str(tx_id))
        return bet
