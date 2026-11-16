"""browser extension: device pairing and scoped connections

Revision ID: b17e3a5c7d9f
Revises: a16b2c4d6e8f
Create Date: 2026-11-17

Adds ``extension_pairings`` and ``extension_connections`` (Phase 17).
Purely additive: two new tables, their indexes and CHECKs; no existing
table is altered, so there is no lock on live data and the previous
application version (which never reads them) is unaffected. Downgrade
drops both tables; the connections' API keys remain in ``api_keys``
(revoke them first if the downgrade is intended to cut extension access).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'b17e3a5c7d9f'
down_revision: Union[str, None] = 'a16b2c4d6e8f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'extension_pairings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_code_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('user_code_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('browser', sa.String(10), nullable=False),
        sa.Column('device_name', sa.String(80), nullable=False),
        sa.Column('extension_version', sa.String(32), nullable=True),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=True),
        sa.Column('granted', postgresql.JSONB(), nullable=True),
        sa.Column('request_ip', sa.String(64), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('pending','approved','denied','redeemed')", name='ck_extension_pairings_status'),
        sa.CheckConstraint("browser IN ('chrome','firefox')", name='ck_extension_pairings_browser'),
    )
    op.create_index('ix_extension_pairings_expires_at', 'extension_pairings', ['expires_at'])
    op.create_table(
        'extension_connections',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('api_key_id', sa.Integer(), sa.ForeignKey('api_keys.id', ondelete='SET NULL'), nullable=True, unique=True),
        sa.Column('browser', sa.String(10), nullable=False),
        sa.Column('device_name', sa.String(80), nullable=False),
        sa.Column('extension_version', sa.String(32), nullable=True),
        sa.Column('permissions', postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('domain_rules', postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('action_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("browser IN ('chrome','firefox')", name='ck_extension_connections_browser'),
    )
    op.create_index('ix_extension_connections_user_id', 'extension_connections', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_extension_connections_user_id', table_name='extension_connections')
    op.drop_table('extension_connections')
    op.drop_index('ix_extension_pairings_expires_at', table_name='extension_pairings')
    op.drop_table('extension_pairings')
