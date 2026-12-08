from __future__ import annotations

from fastapi import FastAPI

from ledger_core.app import Module

from . import models  # noqa: F401 - register tables
from .compliance import ComplianceService
from .config import GamingSettings
from .engine import EngineConfig, GameEngine
from .routers import ROUTERS


def module(settings: GamingSettings | None = None) -> Module:
    settings = settings or GamingSettings()
    compliance = ComplianceService(settings)
    engine = GameEngine(
        EngineConfig(house_edge_bp=settings.house_edge_bp, min_stake=settings.min_stake, max_stake=settings.max_stake)
    )

    def setup(app: FastAPI) -> None:
        app.state.gaming_engine = engine
        app.state.gaming_compliance = compliance

    return Module(
        name="licensed_gaming",
        routers=ROUTERS,
        public_topic_prefixes=("round.",),
        deposit_guards=(compliance.deposit_guard,),
        setup=setup,
    )
