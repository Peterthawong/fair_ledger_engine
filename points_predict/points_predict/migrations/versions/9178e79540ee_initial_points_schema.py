"""initial points schema

Revision ID: 9178e79540ee
Revises: 
Create Date: 2026-12-09 08:21:06.963726
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '9178e79540ee'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('points_markets',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('outcomes', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('currency', sa.String(length=8), nullable=False),
    sa.Column('state', sa.Enum('open', 'closed', 'resolved', 'void', name='points_market_state'), nullable=False),
    sa.Column('rake_bp', sa.Integer(), nullable=False),
    sa.Column('resolved_outcome', sa.Integer(), nullable=True),
    sa.Column('closes_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('meta', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.CheckConstraint('rake_bp >= 0 AND rake_bp < 10000', name='ck_market_rake'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_points_markets_tenant_id'), 'points_markets', ['tenant_id'], unique=False)
    op.create_table('points_predictions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('market_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('outcome', sa.Integer(), nullable=False),
    sa.Column('stake', sa.BigInteger(), nullable=False),
    sa.Column('payout', sa.BigInteger(), nullable=True),
    sa.Column('state', sa.Enum('placed', 'won', 'lost', 'refunded', name='points_prediction_state'), nullable=False),
    sa.Column('placed_tx_id', sa.Uuid(), nullable=False),
    sa.Column('settle_tx_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.CheckConstraint('stake > 0', name='ck_prediction_stake_positive'),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ),
    sa.ForeignKeyConstraint(['market_id'], ['points_markets.id'], ),
    sa.ForeignKeyConstraint(['placed_tx_id'], ['ledger_transactions.id'], ),
    sa.ForeignKeyConstraint(['settle_tx_id'], ['ledger_transactions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('placed_tx_id')
    )
    op.create_index('ix_points_predictions_market', 'points_predictions', ['market_id', 'id'], unique=False)
    op.create_index(op.f('ix_points_predictions_tenant_id'), 'points_predictions', ['tenant_id'], unique=False)
    op.create_index('ix_points_predictions_user', 'points_predictions', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_points_predictions_user', table_name='points_predictions')
    op.drop_index(op.f('ix_points_predictions_tenant_id'), table_name='points_predictions')
    op.drop_index('ix_points_predictions_market', table_name='points_predictions')
    op.drop_table('points_predictions')
    op.drop_index(op.f('ix_points_markets_tenant_id'), table_name='points_markets')
    op.drop_table('points_markets')
    sa.Enum(name='points_prediction_state').drop(op.get_bind(), checkfirst=True)
    sa.Enum(name='points_market_state').drop(op.get_bind(), checkfirst=True)
