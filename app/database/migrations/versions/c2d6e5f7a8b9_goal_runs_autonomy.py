"""autonomous goal runs on workflow_runs

Revision ID: c2d6e5f7a8b9
Revises: b1c5d4e6f7a8
Create Date: 2026-11-16

A goal run is a workflow run whose definition is produced by a planner
instead of a stored workflow. ``workflow_id`` becomes nullable, and the
run gains ``goal``, ``project_id``, ``budget``, ``deadline_at`` and a
durable ``decisions`` log.

Operational impact: DROP NOT NULL, nullable ADD COLUMN and one ADD COLUMN with a
constant default are metadata-only on PostgreSQL 16; the CHECK is replaced on
a small table. Existing rows satisfy the new constraints unchanged.

Downgrade deletes goal runs (they have no workflow to point at) before
restoring NOT NULL.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'c2d6e5f7a8b9'
down_revision: Union[str, None] = 'b1c5d4e6f7a8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('workflow_runs', 'workflow_id', existing_type=sa.Integer(), nullable=True)
    op.add_column('workflow_runs', sa.Column('goal', sa.Text(), nullable=True))
    op.add_column('workflow_runs', sa.Column('project_id', sa.Integer(), nullable=True))
    op.add_column('workflow_runs', sa.Column('budget', postgresql.JSONB(), nullable=True))
    op.add_column('workflow_runs', sa.Column('deadline_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        'workflow_runs',
        sa.Column('decisions', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.create_foreign_key(
        'fk_workflow_runs_project_id', 'workflow_runs', 'projects',
        ['project_id'], ['id'], ondelete='SET NULL',
    )
    op.create_index('ix_workflow_runs_project_id', 'workflow_runs', ['project_id'])
    op.drop_constraint('ck_workflow_runs_trigger', 'workflow_runs', type_='check')
    op.create_check_constraint(
        'ck_workflow_runs_trigger', 'workflow_runs', "trigger IN ('manual','schedule','goal')"
    )
    op.create_check_constraint(
        'ck_workflow_runs_goal_shape', 'workflow_runs',
        "(trigger = 'goal') = (workflow_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint('ck_workflow_runs_goal_shape', 'workflow_runs', type_='check')
    op.execute("DELETE FROM workflow_runs WHERE trigger = 'goal'")
    op.drop_constraint('ck_workflow_runs_trigger', 'workflow_runs', type_='check')
    op.create_check_constraint('ck_workflow_runs_trigger', 'workflow_runs', "trigger IN ('manual','schedule')")
    op.drop_index('ix_workflow_runs_project_id', table_name='workflow_runs')
    op.drop_constraint('fk_workflow_runs_project_id', 'workflow_runs', type_='foreignkey')
    for column in ('decisions', 'deadline_at', 'budget', 'project_id', 'goal'):
        op.drop_column('workflow_runs', column)
    op.alter_column('workflow_runs', 'workflow_id', existing_type=sa.Integer(), nullable=False)
