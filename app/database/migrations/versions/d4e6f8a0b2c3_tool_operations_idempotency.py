"""tool_operations: durable idempotency records for side-effecting tool calls

Revision ID: d4e6f8a0b2c3
Revises: b3d5f7a9c1e4
Create Date: 2026-11-29

Adds the ledger app/tools/idempotency.py keeps for every side-effecting
tool call made inside a workflow/goal run or a chat execution:

* one row per operation, exactly one scope (``workflow_run_id`` or
  ``execution_id``, both FK ON DELETE CASCADE, so deleting a run, a
  conversation or a user removes its operations), owner ``user_id``
  (FK ON DELETE CASCADE);
* UNIQUE ``operation_key`` -- the concurrency guard: duplicate dispatches
  of the same operation race on this index and exactly one wins;
* a partial index on the (small) set of ``uncertain`` operations per user,
  which the reconciliation list reads.

Locking / operational impact: a new, empty table; CREATE TABLE and its
indexes take no lock on any existing table except the brief SHARE ROW
EXCLUSIVE locks on the referenced tables needed to add the foreign keys.
No existing data is read or rewritten.

Compatibility: the previous application version never reads or writes the
table, so old and new versions can run against the upgraded schema.

Downgrade drops the table: the idempotency history (and any operation still
marked ``uncertain``) is lost; after a downgrade, a recovered step may run
its side effects again exactly as before this revision.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'd4e6f8a0b2c3'
down_revision: Union[str, None] = 'b3d5f7a9c1e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'tool_operations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('execution_id', sa.Integer(), nullable=True),
        sa.Column('workflow_run_id', sa.Integer(), nullable=True),
        sa.Column('step_key', sa.String(length=120), nullable=False),
        sa.Column('tool_id', sa.String(length=64), nullable=False),
        sa.Column('operation_key', sa.String(length=64), nullable=False),
        sa.Column('arguments_digest', sa.String(length=64), nullable=False),
        sa.Column('ordinal', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('side_effect', sa.String(length=16), nullable=False),
        sa.Column('provider_idempotent', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False),
        sa.Column('executor_attempt', sa.Integer(), nullable=True),
        sa.Column('tries', sa.Integer(), server_default='0', nullable=False),
        sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('reference', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('result_sealed', sa.Text(), nullable=True),
        sa.Column('error', sa.String(length=500), nullable=True),
        sa.Column('resolution', sa.String(length=32), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','executing','completed','failed','uncertain')",
            name='ck_tool_operations_status',
        ),
        sa.CheckConstraint(
            'num_nonnulls(execution_id, workflow_run_id) = 1', name='ck_tool_operations_one_scope'
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workflow_run_id'], ['workflow_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ux_tool_operations_operation_key', 'tool_operations', ['operation_key'], unique=True)
    op.create_index('ix_tool_operations_user_id_id', 'tool_operations', ['user_id', 'id'])
    op.create_index('ix_tool_operations_workflow_run_id', 'tool_operations', ['workflow_run_id'])
    op.create_index('ix_tool_operations_execution_id', 'tool_operations', ['execution_id'])
    op.create_index(
        'ix_tool_operations_user_id_uncertain', 'tool_operations', ['user_id'],
        postgresql_where=sa.text("status = 'uncertain'"),
    )


def downgrade() -> None:
    op.drop_index('ix_tool_operations_user_id_uncertain', table_name='tool_operations')
    op.drop_index('ix_tool_operations_execution_id', table_name='tool_operations')
    op.drop_index('ix_tool_operations_workflow_run_id', table_name='tool_operations')
    op.drop_index('ix_tool_operations_user_id_id', table_name='tool_operations')
    op.drop_index('ux_tool_operations_operation_key', table_name='tool_operations')
    op.drop_table('tool_operations')
