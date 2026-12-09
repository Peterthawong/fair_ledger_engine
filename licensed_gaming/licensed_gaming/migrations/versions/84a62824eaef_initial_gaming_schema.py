"""initial gaming schema

Revision ID: 84a62824eaef
Revises: 
Create Date: 2026-12-09 08:21:07.626670
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = '84a62824eaef'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('gaming_player_profiles',
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('kyc_status', sa.Enum('pending', 'verified', 'rejected', name='gaming_kyc_status'), nullable=False),
    sa.Column('country', sa.String(length=2), nullable=True),
    sa.Column('self_excluded_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('max_stake', sa.BigInteger(), nullable=True),
    sa.Column('daily_loss_limit', sa.BigInteger(), nullable=True),
    sa.Column('daily_deposit_limit', sa.BigInteger(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('tenant_id', 'user_id')
    )
    op.create_table('gaming_rounds',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('game', sa.String(length=16), nullable=False),
    sa.Column('currency', sa.String(length=8), nullable=False),
    sa.Column('state', sa.Enum('open', 'locked', 'settled', 'cancelled', name='gaming_round_state'), nullable=False),
    sa.Column('server_seed', sa.String(length=64), nullable=False),
    sa.Column('server_seed_hash', sa.String(length=64), nullable=False),
    sa.Column('client_seed', sa.String(length=64), nullable=True),
    sa.Column('nonce', sa.Integer(), nullable=False),
    sa.Column('result', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('locked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('settled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_gaming_rounds_tenant_id'), 'gaming_rounds', ['tenant_id'], unique=False)
    op.create_table('gaming_bets',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('round_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('account_id', sa.Uuid(), nullable=False),
    sa.Column('stake', sa.BigInteger(), nullable=False),
    sa.Column('target', sa.Integer(), nullable=False),
    sa.Column('multiplier_bp', sa.Integer(), nullable=False),
    sa.Column('potential_payout', sa.BigInteger(), nullable=False),
    sa.Column('payout', sa.BigInteger(), nullable=True),
    sa.Column('client_seed', sa.String(length=64), nullable=False),
    sa.Column('state', sa.Enum('placed', 'won', 'lost', 'refunded', name='gaming_bet_state'), nullable=False),
    sa.Column('placed_tx_id', sa.Uuid(), nullable=False),
    sa.Column('settle_tx_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.CheckConstraint('potential_payout >= stake', name='ck_bet_payout_ge_stake'),
    sa.CheckConstraint('stake > 0', name='ck_bet_stake_positive'),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ),
    sa.ForeignKeyConstraint(['placed_tx_id'], ['ledger_transactions.id'], ),
    sa.ForeignKeyConstraint(['round_id'], ['gaming_rounds.id'], ),
    sa.ForeignKeyConstraint(['settle_tx_id'], ['ledger_transactions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('placed_tx_id')
    )
    op.create_index('ix_gaming_bets_round_id_id', 'gaming_bets', ['round_id', 'id'], unique=False)
    op.create_index(op.f('ix_gaming_bets_tenant_id'), 'gaming_bets', ['tenant_id'], unique=False)
    op.create_index('ix_gaming_bets_user_created', 'gaming_bets', ['user_id', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_gaming_bets_user_created', table_name='gaming_bets')
    op.drop_index(op.f('ix_gaming_bets_tenant_id'), table_name='gaming_bets')
    op.drop_index('ix_gaming_bets_round_id_id', table_name='gaming_bets')
    op.drop_table('gaming_bets')
    op.drop_index(op.f('ix_gaming_rounds_tenant_id'), table_name='gaming_rounds')
    op.drop_table('gaming_rounds')
    op.drop_table('gaming_player_profiles')
    sa.Enum(name='gaming_bet_state').drop(op.get_bind(), checkfirst=True)
    sa.Enum(name='gaming_round_state').drop(op.get_bind(), checkfirst=True)
    sa.Enum(name='gaming_kyc_status').drop(op.get_bind(), checkfirst=True)
