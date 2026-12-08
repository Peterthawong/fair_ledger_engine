"""Run: ``uvicorn licensed_gaming.app:app``"""

from __future__ import annotations

from fastapi import FastAPI

from ledger_core.app import create_app as create_core_app
from ledger_core.config import Settings

from .config import GamingSettings
from .module import module


def create_app(settings: Settings | None = None, gaming: GamingSettings | None = None, **kwargs: object) -> FastAPI:
    settings = settings or Settings(app_title="Licensed Gaming")
    return create_core_app(settings, modules=[module(gaming)], **kwargs)  # type: ignore[arg-type]


def __getattr__(name: str) -> object:
    if name == "app":
        return create_app()
    raise AttributeError(name)
