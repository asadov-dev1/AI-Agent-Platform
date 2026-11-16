"""ops alert rules, alert events and audit seals. Additive only (3 new tables);
nothing existing is altered. Downgrade drops the three tables (alert history and
audit seals are lost; audit_logs itself is untouched).

Revision ID: c2a4e6f8b1d3
Revises: b9e2a4c6d8f0
Create Date: 2026-11-16 23:38:36.877323

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c2a4e6f8b1d3'
down_revision: Union[str, None] = 'b9e2a4c6d8f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('audit_seals',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('first_audit_id', sa.BigInteger(), nullable=False),
    sa.Column('last_audit_id', sa.BigInteger(), nullable=False),
    sa.Column('row_count', sa.Integer(), nullable=False),
    sa.Column('chain_hash', sa.String(length=64), nullable=False),
    sa.Column('mac', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('uq_audit_seals_last_audit_id', 'audit_seals', ['last_audit_id'], unique=True)
    op.create_table('ops_alert_events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('rule_key', sa.String(length=64), nullable=False),
    sa.Column('fingerprint', sa.String(length=160), nullable=False),
    sa.Column('severity', sa.String(length=8), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='firing', nullable=False),
    sa.Column('value', sa.Numeric(precision=24, scale=6), nullable=True),
    sa.Column('threshold', sa.Numeric(precision=18, scale=6), nullable=True),
    sa.Column('summary', sa.String(length=300), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('first_fired_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_notified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('notify_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('acknowledged_by', sa.Integer(), nullable=True),
    sa.Column('acknowledged_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("severity IN ('info','warn','page')", name='ck_ops_alert_events_severity'),
    sa.CheckConstraint("status IN ('firing','resolved')", name='ck_ops_alert_events_status'),
    sa.ForeignKeyConstraint(['acknowledged_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_ops_alert_events_rule_key_id', 'ops_alert_events', ['rule_key', 'id'], unique=False)
    op.create_index('ix_ops_alert_events_status_id', 'ops_alert_events', ['status', 'id'], unique=False)
    op.create_index('uq_ops_alert_events_open', 'ops_alert_events', ['fingerprint'], unique=True, postgresql_where=sa.text("status = 'firing'"))
    op.create_table('ops_alert_rules',
    sa.Column('rule_key', sa.String(length=64), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('threshold', sa.Numeric(precision=18, scale=6), nullable=True),
    sa.Column('severity', sa.String(length=8), nullable=True),
    sa.Column('cooldown_seconds', sa.Integer(), nullable=True),
    sa.Column('updated_by', sa.Integer(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("severity IN ('info','warn','page')", name='ck_ops_alert_rules_severity'),
    sa.CheckConstraint('threshold >= 0', name='ck_ops_alert_rules_threshold'),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('rule_key')
    )


def downgrade() -> None:
    op.drop_table('ops_alert_rules')
    op.drop_index('uq_ops_alert_events_open', table_name='ops_alert_events', postgresql_where=sa.text("status = 'firing'"))
    op.drop_index('ix_ops_alert_events_status_id', table_name='ops_alert_events')
    op.drop_index('ix_ops_alert_events_rule_key_id', table_name='ops_alert_events')
    op.drop_table('ops_alert_events')
    op.drop_index('uq_audit_seals_last_audit_id', table_name='audit_seals')
    op.drop_table('audit_seals')
