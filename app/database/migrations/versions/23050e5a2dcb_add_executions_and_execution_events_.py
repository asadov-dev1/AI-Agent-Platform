"""add executions and execution events tables

Revision ID: 23050e5a2dcb
Revises: 0243361a036e
Create Date: 2026-10-12 22:54:49.397880

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '23050e5a2dcb'
down_revision: Union[str, None] = '0243361a036e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Execution state is keyed by message id (one execution per message),
    # so the primary key is also the FK to messages.
    op.create_table('executions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('conversation_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('selected_agent_id', sa.String(length=64), nullable=True),
    sa.Column('selected_model', sa.String(length=128), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['id'], ['messages.id'], ondelete='CASCADE', name='fk_executions_message'),
    sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('id', name='uq_executions_pkey')
    )
    op.create_table('execution_events',
    sa.Column('event_id', sa.Integer(), nullable=False),
    sa.Column('execution_id', sa.Integer(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('event_type', sa.String(length=32), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], ondelete='CASCADE', name='fk_execution_events_execution'),
    sa.PrimaryKeyConstraint('event_id'),
    sa.UniqueConstraint('execution_id', 'sequence', name='uq_execution_events_execution_id_sequence'),
    sa.CheckConstraint("event_type IN ('execution_queued', 'execution_started', 'execution_completed', 'execution_failed')", name='ck_execution_events_event_type')
    )
    op.create_table('outbox',
    sa.Column('outbox_id', sa.Integer(), nullable=False),
    sa.Column('message_id', sa.Integer(), nullable=False),
    sa.Column('task_type', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False, server_default='pending'),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE', name='fk_outbox_message'),
    sa.PrimaryKeyConstraint('outbox_id')
    )
    op.create_index(op.f('ix_outbox_message_id_status'), 'outbox', ['message_id', 'status'], unique=True)


def downgrade() -> None:
    op.drop_index(op.f('ix_outbox_message_id_status'), table_name='outbox')
    op.drop_table('outbox')
    op.drop_table('execution_events')
    op.drop_table('executions')
