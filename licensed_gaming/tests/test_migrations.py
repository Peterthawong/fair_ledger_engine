from ledger_core.testing import assert_migrations_in_sync


async def test_gaming_migrations_match_models() -> None:
    await assert_migrations_in_sync(["core", "gaming"])
