"""Responsible-gaming and jurisdiction controls.

Checks run inside the same DB transaction as the bet/deposit and lock the player's profile row
(``FOR UPDATE``), so two concurrent bets cannot both slip under a loss limit.

Player-facing rules:
  * limits can only be *lowered* (or first set) by the player; raising them is an operator action
  * self-exclusion can only be extended, never shortened, through the API
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ledger_core.ledger.errors import DomainError, InvalidRequest
from ledger_core.ledger.models import Account, AccountKind, Entry, JournalTransaction

from .config import GamingSettings
from .models import Bet, BetState, KycStatus, PlayerProfile


class ComplianceBlocked(DomainError):
    status_code = 403
    code = "compliance_blocked"


LIMIT_FIELDS = ("max_stake", "daily_loss_limit", "daily_deposit_limit")


class ComplianceService:
    def __init__(self, settings: GamingSettings | None = None) -> None:
        self.settings = settings or GamingSettings()

    # ------------------------------------------------------------ profile

    async def get_profile(self, session: AsyncSession, user_id: str, *, lock: bool = False) -> PlayerProfile:
        await session.execute(
            pg_insert(PlayerProfile).values(user_id=user_id).on_conflict_do_nothing(index_elements=["tenant_id", "user_id"])
        )
        stmt = select(PlayerProfile).where(PlayerProfile.user_id == user_id).execution_options(populate_existing=True)
        if lock:
            stmt = stmt.with_for_update()
        return (await session.execute(stmt)).scalar_one()

    async def set_player_limits(self, session: AsyncSession, user_id: str, changes: dict[str, int | None]) -> PlayerProfile:
        profile = await self.get_profile(session, user_id, lock=True)
        for name, new in changes.items():
            if name not in LIMIT_FIELDS:
                raise InvalidRequest(f"unknown limit {name!r}")
            if new is not None and new <= 0:
                raise InvalidRequest(f"{name} must be positive")
            current = getattr(profile, name)
            if new is None or (current is not None and new > current):
                raise ComplianceBlocked(
                    f"{name} can only be lowered by the player; contact support to raise it",
                    limit=name,
                    current=current,
                )
            setattr(profile, name, new)
        return profile

    async def self_exclude(self, session: AsyncSession, user_id: str, days: int) -> PlayerProfile:
        if not 1 <= days <= 3650:
            raise InvalidRequest("days must be between 1 and 3650")
        profile = await self.get_profile(session, user_id, lock=True)
        until = datetime.now(UTC) + timedelta(days=days)
        if profile.self_excluded_until is None or until > profile.self_excluded_until:
            profile.self_excluded_until = until
        return profile

    async def admin_update(self, session: AsyncSession, user_id: str, fields: dict[str, object]) -> PlayerProfile:
        profile = await self.get_profile(session, user_id, lock=True)
        for name, value in fields.items():
            if name not in (*LIMIT_FIELDS, "kyc_status", "country"):
                raise InvalidRequest(f"field {name!r} cannot be changed")
            setattr(profile, name, value)
        return profile

    # ------------------------------------------------------------ checks

    def check_country(self, country: str | None) -> None:
        s = self.settings
        c = country.upper() if country else None
        if c is None or c in ("XX", "T1"):  # Cloudflare: unknown / Tor
            if not s.allow_unknown_country:
                raise ComplianceBlocked("location could not be determined", reason="unknown_country")
            return
        if c in s.blocked_countries or (s.allowed_countries and c not in s.allowed_countries):
            raise ComplianceBlocked("service is not available in your jurisdiction", reason="geo_blocked", country=c)

    def _check_player(self, profile: PlayerProfile) -> None:
        if self.settings.require_kyc and profile.kyc_status != KycStatus.VERIFIED:
            raise ComplianceBlocked("identity verification required", reason="kyc_required")
        if profile.self_excluded_until and profile.self_excluded_until > datetime.now(UTC):
            raise ComplianceBlocked(
                "account is self-excluded", reason="self_excluded", until=profile.self_excluded_until.isoformat()
            )
        if profile.country:
            self.check_country(profile.country)

    def _window_start(self) -> datetime:
        return datetime.now(UTC) - timedelta(hours=self.settings.limit_window_hours)

    async def exposure_in_window(self, session: AsyncSession, user_id: str) -> int:
        """Worst-case net loss in the window: settled losses net of wins + stakes of open bets."""
        row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(Bet.stake), 0),
                    func.coalesce(func.sum(func.coalesce(Bet.payout, 0)), 0),
                ).where(
                    Bet.user_id == user_id,
                    Bet.created_at >= self._window_start(),
                    Bet.state != BetState.REFUNDED,
                )
            )
        ).one()
        return int(row[0]) - int(row[1])

    async def deposits_in_window(self, session: AsyncSession, user_id: str, currency: str) -> int:
        total = (
            await session.execute(
                select(func.coalesce(func.sum(Entry.amount), 0))
                .join(JournalTransaction, JournalTransaction.id == Entry.transaction_id)
                .join(Account, Account.id == Entry.account_id)
                .where(
                    Account.owner_id == user_id,
                    Account.kind == AccountKind.USER,
                    Account.currency == currency,
                    JournalTransaction.kind == "deposit",
                    JournalTransaction.created_at >= self._window_start(),
                )
            )
        ).scalar_one()
        return int(total)

    async def check_bet(self, session: AsyncSession, user_id: str, stake: int, country: str | None) -> None:
        self.check_country(country)
        profile = await self.get_profile(session, user_id, lock=True)
        self._check_player(profile)
        if profile.max_stake is not None and stake > profile.max_stake:
            raise ComplianceBlocked("stake exceeds your limit", reason="max_stake", limit=profile.max_stake)
        if profile.daily_loss_limit is not None:
            exposure = await self.exposure_in_window(session, user_id)
            if exposure + stake > profile.daily_loss_limit:
                raise ComplianceBlocked(
                    "bet would exceed your loss limit",
                    reason="loss_limit",
                    limit=profile.daily_loss_limit,
                    exposure=exposure,
                )

    async def deposit_guard(self, session: AsyncSession, user_id: str, amount: int, currency: str) -> None:
        """Registered with ledger_core as a deposit guard."""
        profile = await self.get_profile(session, user_id, lock=True)
        self._check_player(profile)
        if profile.daily_deposit_limit is not None:
            deposited = await self.deposits_in_window(session, user_id, currency)
            if deposited + amount > profile.daily_deposit_limit:
                raise ComplianceBlocked(
                    "deposit would exceed the player's deposit limit",
                    reason="deposit_limit",
                    limit=profile.daily_deposit_limit,
                    deposited=deposited,
                )
