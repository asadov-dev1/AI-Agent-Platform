"""add_sandbox_tables

Revision ID: 04bbce1cafd7
Revises: 87d7b7836dcd
Create Date: 2026-10-13 01:34:17.899926

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '04bbce1cafd7'
down_revision: Union[str, None] = '87d7b7836dcd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('sandboxes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('conversation_id', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False, server_default='queued'),
    sa.Column('runtime', sa.String(length=16), nullable=False),
    sa.Column('command', sa.Text(), nullable=False),
    sa.Column('files', postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default='{}'),
    sa.Column('environment', postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default='{}'),
    sa.Column('stdout', sa.Text(), nullable=True),
    sa.Column('stderr', sa.Text(), nullable=True),
    sa.Column('exit_code', sa.Integer(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('cpu_limit', sa.Float(), nullable=True),
    sa.Column('memory_limit_mb', sa.Integer(), nullable=True),
    sa.Column('timeout_seconds', sa.Integer(), nullable=False, server_default='30'),
    sa.Column('max_output_bytes', sa.Integer(), nullable=False, server_default='1048576'),
    sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.CheckConstraint("status IN ('queued','starting','running','completed','failed','timed_out','terminated')", name='ck_sandboxes_status'),
    sa.CheckConstraint("runtime IN ('python','node')", name='ck_sandboxes_runtime')
    )
    op.create_index(op.f('ix_sandboxes_project_id_created_at'), 'sandboxes', ['project_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_sandboxes_user_id_created_at'), 'sandboxes', ['user_id', 'created_at'], unique=False)
    op.create_table('sandbox_events',
    sa.Column('event_id', sa.Integer(), nullable=False),
    sa.Column('sandbox_id', sa.Integer(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('event_type', sa.String(length=32), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default='{}'),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['sandbox_id'], ['sandboxes.id'], ondelete='CASCADE', name='fk_sandbox_events_sandbox'),
    sa.PrimaryKeyConstraint('event_id'),
    sa.UniqueConstraint('sandbox_id', 'sequence', name='uq_sandbox_events_sandbox_id_sequence'),
    sa.CheckConstraint("event_type IN ('sandbox_queued','sandbox_starting','sandbox_started','sandbox_completed','sandbox_failed','sandbox_timed_out','sandbox_terminated')", name='ck_sandbox_events_event_type')
    )


def downgrade() -> None:
    op.drop_table('sandbox_events')
    op.drop_index(op.f('ix_sandboxes_user_id_created_at'), table_name='sandboxes')
    op.drop_index(op.f('ix_sandboxes_project_id_created_at'), table_name='sandboxes')
    op.drop_table('sandboxes')
