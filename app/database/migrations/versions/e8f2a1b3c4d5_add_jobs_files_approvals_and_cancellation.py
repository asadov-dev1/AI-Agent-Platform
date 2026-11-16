"""add background jobs, project files, tool approvals and execution cancellation

Revision ID: e8f2a1b3c4d5
Revises: d7e1f0a2b3c4
Create Date: 2026-11-15

* ``background_jobs`` + ``outbox.job_id``: a third kind of outbox target
  next to chat messages and sandboxes. The "exactly one target" CHECK is
  replaced by ``num_nonnulls(message_id, sandbox_id, job_id) = 1``; every
  existing row has exactly one of the first two set, so it validates.
* ``project_files`` / ``message_attachments``: uploaded project files and
  their attachment to user messages.
* ``tool_approvals``: human-in-the-loop decisions on tool calls.
* ``executions.status`` gets its CHECK constraint (declared by the ORM
  but never created by a migration) including the new ``cancelled``; ``execution_events`` gains
  the event types that report cancellation, approvals, memory recall and
  model fallback.

Constraint swaps take a brief ACCESS EXCLUSIVE lock and one validating
scan of ``outbox`` / ``executions`` / ``execution_events``.

Downgrade removes rows that only the new schema can represent (job
outbox rows, cancelled executions are folded into ``failed``, the new
event types are deleted) before restoring the old constraints.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e8f2a1b3c4d5'
down_revision: Union[str, None] = 'd7e1f0a2b3c4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_EVENT_CONSTRAINT = 'ck_execution_events_event_type'
_PREVIOUS_EVENT_TYPES = (
    "'execution_queued','agent_selected','execution_started','execution_completed','execution_failed','execution_contribution','tool_started','tool_completed','tool_failed','message_update'"
)
_ADDED_EVENT_TYPES = (
    "'execution_cancelled','approval_requested','approval_resolved','memory_recalled','model_fallback'"
)
_NEW_EVENT_TYPES = _PREVIOUS_EVENT_TYPES + "," + _ADDED_EVENT_TYPES

_EXECUTION_STATUS_CONSTRAINT = 'ck_executions_status'
_OUTBOX_REF_CONSTRAINT = 'ck_outbox_one_task_ref'


def upgrade() -> None:
    op.create_table('background_jobs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('job_type', sa.String(length=48), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled')", name='ck_background_jobs_status'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_background_jobs_open_heartbeat', 'background_jobs', ['status', 'heartbeat_at'], unique=False, postgresql_where=sa.text("status IN ('queued','running')"))
    op.create_index('ix_background_jobs_user_id_id', 'background_jobs', ['user_id', 'id'], unique=False)
    op.create_table('project_files',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('content_type', sa.String(length=127), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('storage_key', sa.String(length=255), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('extracted_text', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('uploaded','processing','ready','failed')", name='ck_project_files_status'),
    sa.CheckConstraint('size_bytes >= 0', name='ck_project_files_size_bytes'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('storage_key')
    )
    op.create_index('ix_project_files_project_id_id', 'project_files', ['project_id', 'id'], unique=False)
    op.create_table('message_attachments',
    sa.Column('message_id', sa.Integer(), nullable=False),
    sa.Column('file_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['file_id'], ['project_files.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('message_id', 'file_id')
    )
    op.create_index('ix_message_attachments_file_id', 'message_attachments', ['file_id'], unique=False)
    op.create_table('tool_approvals',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('execution_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('tool_id', sa.String(length=64), nullable=False),
    sa.Column('risk_level', sa.String(length=16), nullable=False),
    sa.Column('arguments', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('pending','approved','rejected','expired')", name='ck_tool_approvals_status'),
    sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_tool_approvals_execution_id', 'tool_approvals', ['execution_id'], unique=False)
    op.create_index('ix_tool_approvals_user_id_id', 'tool_approvals', ['user_id', 'id'], unique=False)
    op.create_index('ix_tool_approvals_user_id_pending', 'tool_approvals', ['user_id'], unique=False, postgresql_where=sa.text("status = 'pending'"))
    op.add_column('outbox', sa.Column('job_id', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_outbox_job_id_background_jobs', 'outbox', 'background_jobs', ['job_id'], ['id'], ondelete='CASCADE')
    op.create_index('uq_outbox_job_id_status', 'outbox', ['job_id', 'status'], unique=True, postgresql_where=sa.text('job_id IS NOT NULL'))
    op.drop_constraint(_OUTBOX_REF_CONSTRAINT, 'outbox', type_='check')
    op.create_check_constraint(
        _OUTBOX_REF_CONSTRAINT, 'outbox', 'num_nonnulls(message_id, sandbox_id, job_id) = 1'
    )
    # The ORM has always declared this constraint, but no earlier revision
    # created it, so databases built purely from migrations do not have
    # it. IF EXISTS covers both histories; the constraint is then created
    # for real, with 'cancelled' included.
    op.execute(f'ALTER TABLE executions DROP CONSTRAINT IF EXISTS {_EXECUTION_STATUS_CONSTRAINT}')
    op.create_check_constraint(
        _EXECUTION_STATUS_CONSTRAINT, 'executions',
        "status IN ('pending','running','completed','failed','cancelled')",
    )
    op.drop_constraint(_EVENT_CONSTRAINT, 'execution_events', type_='check')
    op.create_check_constraint(
        _EVENT_CONSTRAINT, 'execution_events', f"event_type IN ({_NEW_EVENT_TYPES})"
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM execution_events WHERE event_type IN ({_ADDED_EVENT_TYPES})")
    op.drop_constraint(_EVENT_CONSTRAINT, 'execution_events', type_='check')
    op.create_check_constraint(
        _EVENT_CONSTRAINT, 'execution_events', f"event_type IN ({_PREVIOUS_EVENT_TYPES})"
    )
    op.execute("UPDATE executions SET status = 'failed' WHERE status = 'cancelled'")
    # Restores the pre-revision state, in which the constraint did not exist.
    op.drop_constraint(_EXECUTION_STATUS_CONSTRAINT, 'executions', type_='check')
    op.execute('DELETE FROM outbox WHERE job_id IS NOT NULL')
    op.drop_constraint(_OUTBOX_REF_CONSTRAINT, 'outbox', type_='check')
    op.create_check_constraint(
        _OUTBOX_REF_CONSTRAINT, 'outbox', '(message_id IS NOT NULL) != (sandbox_id IS NOT NULL)'
    )
    op.drop_index('uq_outbox_job_id_status', table_name='outbox', postgresql_where=sa.text('job_id IS NOT NULL'))
    op.drop_constraint('fk_outbox_job_id_background_jobs', 'outbox', type_='foreignkey')
    op.drop_column('outbox', 'job_id')
    op.drop_table('tool_approvals')
    op.drop_table('message_attachments')
    op.drop_table('project_files')
    op.drop_table('background_jobs')
