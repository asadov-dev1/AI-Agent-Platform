"""add platform roles, audit log, user quotas and notifications

Revision ID: d7e1f0a2b3c4
Revises: c5d2a8f1e39b
Create Date: 2026-11-15

Operational impact:

* ``users.role`` is added NOT NULL with a constant default, which
  PostgreSQL 11+ applies as a metadata-only change (no table rewrite).
  Every existing account becomes role ``user``; an administrator is
  promoted explicitly afterwards (``python -m app.maintenance.manage_users
  promote <username>``) -- no account is granted admin by this migration.
* The role CHECK constraint is validated with one scan of ``users``.
* ``ix_usage_records_user_id_created_at`` is a plain (blocking) index
  build; ``usage_records`` only grows by one row per completed message,
  so it is small at the time this ships.
* Three new tables; no existing data is modified.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd7e1f0a2b3c4'
down_revision: Union[str, None] = 'c5d2a8f1e39b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('role', sa.String(length=16), server_default='user', nullable=False))
    op.create_check_constraint('ck_users_role', 'users', "role IN ('user','admin')")
    op.create_index('ix_usage_records_user_id_created_at', 'usage_records', ['user_id', 'created_at'], unique=False)
    op.create_table('audit_logs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('actor_user_id', sa.Integer(), nullable=True),
    sa.Column('action', sa.String(length=64), nullable=False),
    sa.Column('resource_type', sa.String(length=64), nullable=True),
    sa.Column('resource_id', sa.String(length=64), nullable=True),
    sa.Column('outcome', sa.String(length=16), nullable=False),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('ip_address', sa.String(length=64), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("outcome IN ('success','failure','denied')", name='ck_audit_logs_outcome'),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_audit_logs_action_id', 'audit_logs', ['action', 'id'], unique=False)
    op.create_index('ix_audit_logs_actor_user_id_id', 'audit_logs', ['actor_user_id', 'id'], unique=False)
    op.create_index('ix_audit_logs_created_at', 'audit_logs', ['created_at'], unique=False)
    op.create_table('user_quotas',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('monthly_token_limit', sa.BigInteger(), nullable=True),
    sa.Column('monthly_cost_limit_usd', sa.Numeric(precision=12, scale=6), nullable=True),
    sa.Column('daily_message_limit', sa.Integer(), nullable=True),
    sa.Column('updated_by', sa.Integer(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('daily_message_limit IS NULL OR daily_message_limit >= 0', name='ck_user_quotas_daily_message_limit'),
    sa.CheckConstraint('monthly_cost_limit_usd IS NULL OR monthly_cost_limit_usd >= 0', name='ck_user_quotas_monthly_cost_limit_usd'),
    sa.CheckConstraint('monthly_token_limit IS NULL OR monthly_token_limit >= 0', name='ck_user_quotas_monthly_token_limit'),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id')
    )
    op.create_table('notifications',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=48), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('resource_type', sa.String(length=48), nullable=True),
    sa.Column('resource_id', sa.Integer(), nullable=True),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_notifications_user_id_id', 'notifications', ['user_id', 'id'], unique=False)
    op.create_index('ix_notifications_user_id_unread', 'notifications', ['user_id'], unique=False, postgresql_where=sa.text('read_at IS NULL'))


def downgrade() -> None:
    op.drop_table('notifications')
    op.drop_table('user_quotas')
    op.drop_table('audit_logs')
    op.drop_index('ix_usage_records_user_id_created_at', table_name='usage_records')
    op.drop_constraint('ck_users_role', 'users', type_='check')
    op.drop_column('users', 'role')
