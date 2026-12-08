from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from ledger_core.testing import *  # noqa: F403 - engine / sm fixtures
from ledger_core.testing import api_client, make_test_settings
from points_predict.config import PointsSettings
from points_predict.module import module
from points_predict.service import PointsService

PTS = "PTS"


def points_test_settings(**overrides):
    values = {"default_currency": PTS, "non_cashable_currencies": [PTS], "non_transferable_currencies": [PTS]}
    values.update(overrides)
    return make_test_settings(**values)


@pytest.fixture
def points() -> PointsService:
    return PointsService(PointsSettings())


@pytest.fixture
async def api(engine) -> AsyncIterator:  # noqa: F811
    async with api_client(modules=[module(PointsSettings())], settings=points_test_settings()) as pair:
        yield pair
