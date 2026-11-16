"""tool approvals for unattended workflow runs

Revision ID: b1c5d4e6f7a8
Revises: a0b4c3d5e6f7
Create Date: 2026-11-16

``tool_approvals`` was keyed to a chat execution. A workflow run has no
execution, so the table gains a nullable ``workflow_run_id`` and
``execution_id`` becomes nullable; a CHECK requires exactly one of the two.

Operational impact: ``ALTER COLUMN DROP NOT NULL`` and ``ADD COLUMN`` with no
default are metadata-only; the new FK is added NOT VALID-free on an empty
column (no rows reference it), so no long lock. Existing rows are untouched
and satisfy the CHECK (execution_id set, workflow_run_id null).

Downgrade deletes approvals that belong to workflow runs (they cannot be
represented in the old schema) before restoring NOT NULL.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b1c5d4e6f7a8'
down_revision: Union[str, None] = 'a0b4c3d5e6f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('tool_approvals', sa.Column('workflow_run_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_tool_approvals_workflow_run_id', 'tool_approvals', 'workflow_runs',
        ['workflow_run_id'], ['id'], ondelete='CASCADE',
    )
    op.alter_column('tool_approvals', 'execution_id', existing_type=sa.Integer(), nullable=True)
    op.create_check_constraint(
        'ck_tool_approvals_one_scope', 'tool_approvals',
        'num_nonnulls(execution_id, workflow_run_id) = 1',
    )
    op.create_index('ix_tool_approvals_workflow_run_id', 'tool_approvals', ['workflow_run_id'])


def downgrade() -> None:
    op.drop_index('ix_tool_approvals_workflow_run_id', table_name='tool_approvals')
    op.drop_constraint('ck_tool_approvals_one_scope', 'tool_approvals', type_='check')
    op.execute('DELETE FROM tool_approvals WHERE execution_id IS NULL')
    op.alter_column('tool_approvals', 'execution_id', existing_type=sa.Integer(), nullable=False)
    op.drop_constraint('fk_tool_approvals_workflow_run_id', 'tool_approvals', type_='foreignkey')
    op.drop_column('tool_approvals', 'workflow_run_id')
