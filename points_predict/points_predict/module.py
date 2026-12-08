from __future__ import annotations

from fastapi import FastAPI

from ledger_core.app import Module

from . import models  # noqa: F401 - register tables
from .config import PointsSettings
from .routers import ROUTERS
from .service import PointsService


def module(settings: PointsSettings | None = None) -> Module:
    settings = settings or PointsSettings()
    service = PointsService(settings)

    def setup(app: FastAPI) -> None:
        core = app.state.settings
        # Fail fast: points must never be cashable or tradeable, or this stops being free-to-play.
        if settings.currency not in core.non_cashable_currencies:
            raise RuntimeError(f"{settings.currency} must be listed in FLE_NON_CASHABLE_CURRENCIES")
        if settings.currency not in core.non_transferable_currencies:
            raise RuntimeError(f"{settings.currency} must be listed in FLE_NON_TRANSFERABLE_CURRENCIES")
        app.state.points = service

    return Module(
        name="points_predict",
        routers=ROUTERS,
        public_topic_prefixes=("market.",),
        setup=setup,
    )
