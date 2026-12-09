"""Migration component for licensed_gaming (registered via the ``ledger_core.migrations`` entry point)."""

from ledger_core.migrate import Component

COMPONENT = Component(
    name="gaming",
    package="licensed_gaming",
    models="licensed_gaming.models",
    tables=frozenset({"gaming_rounds", "gaming_bets", "gaming_player_profiles"}),
    version_table="alembic_version_gaming",
    order=20,
)
