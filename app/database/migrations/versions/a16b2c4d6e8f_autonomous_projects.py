"""autonomous projects: durable milestone state, checkpoints and budgets

Revision ID: a16b2c4d6e8f
Revises: c2a4e6f8b1d3
Create Date: 2026-11-17

Adds ``autonomous_projects`` (Phase 16): a long-running objective whose
milestones run as goal runs. Purely additive -- one new table, two
indexes, one CHECK on a new table; no existing table is touched, so there
is no lock on live data and the application version before this migration
is unaffected (it never reads the table).

Downgrade drops the table (and with it the project/milestone state; the
goal runs themselves live in workflow_runs and are unaffected).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'a16b2c4d6e8f'
down_revision: Union[str, None] = 'c2a4e6f8b1d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'autonomous_projects',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='SET NULL'), nullable=True),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('milestones', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('checkpoints', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('budget', postgresql.JSONB(), nullable=True),
        sa.Column('config', postgresql.JSONB(), nullable=True),
        sa.Column('total_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cost_usd', sa.String(32), nullable=False, server_default='0.000000'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active','paused','blocked','completed','cancelled')",
            name='ck_autonomous_projects_status',
        ),
    )
    op.create_index('ix_autonomous_projects_owner_id_id', 'autonomous_projects', ['owner_id', 'id'])
    op.create_index('ix_autonomous_projects_status_updated', 'autonomous_projects', ['status', 'updated_at'])


def downgrade() -> None:
    op.drop_index('ix_autonomous_projects_status_updated', table_name='autonomous_projects')
    op.drop_index('ix_autonomous_projects_owner_id_id', table_name='autonomous_projects')
    op.drop_table('autonomous_projects')
