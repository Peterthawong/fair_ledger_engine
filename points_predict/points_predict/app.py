"""Run: ``uvicorn points_predict.app:app``"""

from __future__ import annotations

from fastapi import FastAPI

from ledger_core.app import create_app as create_core_app
from ledger_core.config import Settings

from .config import PointsSettings
from .module import module


def points_core_settings(points: PointsSettings | None = None, **overrides: object) -> Settings:
    cur = (points or PointsSettings()).currency
    values: dict[str, object] = {
        "app_title": "Points Predict",
        "default_currency": cur,
        "non_cashable_currencies": [cur],
        "non_transferable_currencies": [cur],
    }
    values.update(overrides)
    return Settings(**values)


def create_app(settings: Settings | None = None, points: PointsSettings | None = None, **kwargs: object) -> FastAPI:
    return create_core_app(settings or points_core_settings(points), modules=[module(points)], **kwargs)  # type: ignore[arg-type]


def __getattr__(name: str) -> object:
    if name == "app":
        return create_app()
    raise AttributeError(name)
