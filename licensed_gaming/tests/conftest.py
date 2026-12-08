from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from ledger_core.testing import *  # noqa: F403 - engine / sm fixtures
from ledger_core.testing import api_client
from licensed_gaming.config import GamingSettings
from licensed_gaming.module import module


@pytest.fixture
async def api(engine) -> AsyncIterator:  # noqa: F811
    async with api_client(modules=[module(GamingSettings())]) as pair:
        yield pair
