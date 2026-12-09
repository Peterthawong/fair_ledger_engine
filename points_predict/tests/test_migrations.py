from ledger_core.testing import assert_migrations_in_sync


async def test_points_migrations_match_models() -> None:
    await assert_migrations_in_sync(["core", "points"])
