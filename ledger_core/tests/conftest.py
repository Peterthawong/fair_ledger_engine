from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from ledger_core.testing import *  # noqa: F403 - engine / sm fixtures
from ledger_core.testing import api_client


@pytest.fixture
async def api(engine) -> AsyncIterator:  # noqa: F811
    async with api_client() as pair:
        yield pair
