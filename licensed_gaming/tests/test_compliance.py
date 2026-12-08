from __future__ import annotations

import asyncio

import pytest

from ledger_core.ledger.db import run_in_transaction
from ledger_core.testing import ADMIN, CURRENCY, auth_header, fund_operator, fund_user
from licensed_gaming.compliance import ComplianceBlocked, ComplianceService
from licensed_gaming.config import GamingSettings
from licensed_gaming.engine import GameEngine
from licensed_gaming.models import KycStatus

GEO = {"CF-IPCountry": "DE"}


@pytest.fixture
def compliance() -> ComplianceService:
    return ComplianceService(GamingSettings())


async def _verify(sm, compliance: ComplianceService, user: str, **fields) -> None:
    await run_in_transaction(
        sm, lambda s: compliance.admin_update(s, user, {"kyc_status": KycStatus.VERIFIED, "country": "DE", **fields})
    )


async def _bet(sm, engine: GameEngine, compliance: ComplianceService, user: str, round_id, stake: int, key: str,
               country: str | None = "DE"):
    return await run_in_transaction(
        sm,
        lambda s: engine.place_bet(
            s, user_id=user, round_id=round_id, stake=stake, target=5_000, client_seed="s", idempotency_key=key,
            guard=lambda sess: compliance.check_bet(sess, user, stake, country),
        ),
    )


def _reason(exc: pytest.ExceptionInfo[ComplianceBlocked]) -> str:
    return str(exc.value.details["reason"])


@pytest.mark.parametrize(
    "country,reason",
    [("TH", "geo_blocked"), ("th", "geo_blocked"), (None, "unknown_country"), ("XX", "unknown_country"),
     ("T1", "unknown_country")],
)
def test_geo_blocking_fails_closed(compliance: ComplianceService, country: str | None, reason: str) -> None:
    with pytest.raises(ComplianceBlocked) as exc:
        compliance.check_country(country)
    assert _reason(exc) == reason
    compliance.check_country("DE")


def test_allow_list_restricts_to_licence_footprint() -> None:
    c = ComplianceService(GamingSettings(allowed_countries=["MT", "GB"]))
    c.check_country("MT")
    with pytest.raises(ComplianceBlocked):
        c.check_country("DE")


async def test_kyc_and_self_exclusion_block_bets(sm, compliance: ComplianceService) -> None:
    engine = GameEngine()
    await fund_operator(sm, 1_000_000)
    await fund_user(sm, "alice", 10_000)
    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))

    with pytest.raises(ComplianceBlocked) as exc:
        await _bet(sm, engine, compliance, "alice", rnd.id, 100, "bet-kyc-01")
    assert _reason(exc) == "kyc_required"

    await _verify(sm, compliance, "alice")
    first, created = await _bet(sm, engine, compliance, "alice", rnd.id, 100, "bet-ok-001")
    assert created

    await run_in_transaction(sm, lambda s: compliance.self_exclude(s, "alice", 30))
    with pytest.raises(ComplianceBlocked) as exc:
        await _bet(sm, engine, compliance, "alice", rnd.id, 100, "bet-se-001")
    assert _reason(exc) == "self_excluded"

    # A retry of the bet accepted *before* exclusion still gets its original answer.
    replay, created = await _bet(sm, engine, compliance, "alice", rnd.id, 100, "bet-ok-001")
    assert not created and replay.id == first.id

    # Self-exclusion cannot be shortened through the API.
    profile = await run_in_transaction(sm, lambda s: compliance.self_exclude(s, "alice", 1))
    assert (profile.self_excluded_until - profile.updated_at).days >= 29


async def test_kyc_country_is_checked_even_if_edge_header_lies(sm, compliance: ComplianceService) -> None:
    engine = GameEngine()
    await fund_operator(sm, 1_000_000)
    await fund_user(sm, "bob", 1_000)
    await _verify(sm, compliance, "bob", country="TH")
    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))
    with pytest.raises(ComplianceBlocked) as exc:
        await _bet(sm, engine, compliance, "bob", rnd.id, 100, "bet-vpn-01", country="DE")
    assert _reason(exc) == "geo_blocked"


async def test_max_stake_and_loss_limit(sm, compliance: ComplianceService) -> None:
    engine = GameEngine()
    await fund_operator(sm, 1_000_000)
    await fund_user(sm, "alice", 10_000)
    await _verify(sm, compliance, "alice", max_stake=300, daily_loss_limit=500)
    rnd = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))

    with pytest.raises(ComplianceBlocked) as exc:
        await _bet(sm, engine, compliance, "alice", rnd.id, 301, "bet-big-01")
    assert _reason(exc) == "max_stake"

    # 10 concurrent bets of 100 against a 500 loss limit: the profile row lock lets exactly 5 through.
    results = await asyncio.gather(
        *[_bet(sm, engine, compliance, "alice", rnd.id, 100, f"bet-ll-{i:03d}") for i in range(10)],
        return_exceptions=True,
    )
    ok = [r for r in results if not isinstance(r, Exception)]
    blocked = [r for r in results if isinstance(r, ComplianceBlocked)]
    assert len(ok) == 5 and len(blocked) == 5
    assert all(b.details["reason"] == "loss_limit" for b in blocked)

    # Refunded bets free the exposure again.
    await run_in_transaction(sm, lambda s: engine.cancel_round(s, rnd.id))
    rnd2 = await run_in_transaction(sm, lambda s: engine.open_round(s, currency=CURRENCY))
    _, created = await _bet(sm, engine, compliance, "alice", rnd2.id, 300, "bet-after-1")
    assert created


async def test_player_can_only_lower_limits(sm, compliance: ComplianceService) -> None:
    await _verify(sm, compliance, "alice", daily_loss_limit=1_000)
    p = await run_in_transaction(sm, lambda s: compliance.set_player_limits(s, "alice", {"daily_loss_limit": 400}))
    assert p.daily_loss_limit == 400
    for change in ({"daily_loss_limit": 401}, {"daily_loss_limit": None}):
        with pytest.raises(ComplianceBlocked):
            await run_in_transaction(sm, lambda s, change=change: compliance.set_player_limits(s, "alice", change))
    p = await run_in_transaction(sm, lambda s: compliance.set_player_limits(s, "alice", {"max_stake": 50}))
    assert p.max_stake == 50 and p.daily_loss_limit == 400


async def test_deposit_limit_and_kyc_via_api(api) -> None:
    client, _ = api

    def deposit(amount: int, key: str):
        return client.post("/v1/admin/deposits", json={"user_id": "carol", "amount": amount},
                           headers={**ADMIN, "Idempotency-Key": key})

    blocked = await deposit(100, "dep-carol-01")
    assert blocked.status_code == 403 and blocked.json()["error"]["details"]["reason"] == "kyc_required"

    await client.put("/v1/admin/gaming/players/carol",
                     json={"kyc_status": "verified", "country": "DE", "daily_deposit_limit": 1_000}, headers=ADMIN)
    assert (await deposit(600, "dep-carol-02")).status_code == 200
    over = await deposit(401, "dep-carol-03")
    assert over.status_code == 403 and over.json()["error"]["details"]["reason"] == "deposit_limit"
    assert (await deposit(400, "dep-carol-04")).status_code == 200

    me = await client.get("/v1/gaming/me", headers=auth_header("carol"))
    assert me.json()["daily_deposit_limit"] == 1_000
    lowered = await client.put("/v1/gaming/me/limits", json={"daily_deposit_limit": 500}, headers=auth_header("carol"))
    assert lowered.status_code == 200
    raised = await client.put("/v1/gaming/me/limits", json={"daily_deposit_limit": 5_000}, headers=auth_header("carol"))
    assert raised.status_code == 403

    excl = await client.post("/v1/gaming/me/self-exclude", json={"days": 7}, headers=auth_header("carol"))
    assert excl.status_code == 200 and excl.json()["self_excluded_until"]


async def test_geo_block_via_api(api) -> None:
    client, _ = api
    await client.put("/v1/admin/gaming/players/dave", json={"kyc_status": "verified"}, headers=ADMIN)
    await client.post("/v1/admin/deposits", json={"user_id": "dave", "amount": 1_000},
                      headers={**ADMIN, "Idempotency-Key": "dep-dave-01"})
    await client.post("/v1/admin/operator/fund", json={"amount": 1_000_000},
                      headers={**ADMIN, "Idempotency-Key": "op-fund-01"})
    rnd = (await client.post("/v1/admin/rounds", json={}, headers=ADMIN)).json()
    body = {"stake": 100, "target": 5_000}
    for headers, code in (({"CF-IPCountry": "TH"}, 403), ({}, 403), (GEO, 200)):
        r = await client.post(f"/v1/rounds/{rnd['id']}/bets", json=body,
                              headers={**auth_header("dave"), **headers, "Idempotency-Key": f"bet-geo-{code}-{len(headers)}"})
        assert r.status_code == code, r.text
