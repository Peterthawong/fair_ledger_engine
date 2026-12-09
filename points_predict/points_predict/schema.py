"""Migration component for points_predict (registered via the ``ledger_core.migrations`` entry point)."""

from ledger_core.migrate import Component

COMPONENT = Component(
    name="points",
    package="points_predict",
    models="points_predict.models",
    tables=frozenset({"points_markets", "points_predictions"}),
    version_table="alembic_version_points",
    order=10,
)
