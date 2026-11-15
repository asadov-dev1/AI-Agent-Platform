"""add usage_records table

Revision ID: f3e4d5c6b7a8
Revises: e8f9a0b1c2d3
Create Date: 2026-11-08 00:00:00.000000

Corrected before first application (Phase 1 migration checkpoint). The
original draft of this revision was never applied to any database (the
live database is at e8f9a0b1c2d3 and has no usage_records table), so it
is corrected in place rather than followed by a repair revision:

* the primary key was foreign-keyed to users.id (``['id'] -> users.id``),
  which would reject any record whose id has no user with the same id and
  cascade user deletion into unrelated usage rows -- removed;
* ``metadata`` was created as JSON while every other event/payload column
  in this schema (and the ORM model) is JSONB -- now JSONB;
* ``message_id`` must be unique (one usage record per completed message,
  matching the ORM model and the worker's write-once semantics) -- the
  index is now unique.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'f3e4d5c6b7a8'
down_revision: Union[str, None] = 'e8f9a0b1c2d3'
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.create_table(
        'usage_records',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('conversation_id', sa.Integer(), nullable=True),
        sa.Column('message_id', sa.Integer(), nullable=True),
        sa.Column('model_id', sa.String(length=128), nullable=False),
        sa.Column('agent_id', sa.String(length=64), nullable=True),
        sa.Column('input_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('output_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cost_usd', sa.String(length=32), nullable=False, server_default='0.000000'),
        sa.Column(
            'metadata',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_usage_records_user_id', 'usage_records', ['user_id'])
    op.create_index('ix_usage_records_conversation_id', 'usage_records', ['conversation_id'])
    op.create_index('ix_usage_records_message_id', 'usage_records', ['message_id'], unique=True)
    op.create_index('ix_usage_records_model_id', 'usage_records', ['model_id'])
    op.create_index('ix_usage_records_agent_id', 'usage_records', ['agent_id'])


def downgrade() -> None:
    op.drop_index('ix_usage_records_agent_id', table_name='usage_records')
    op.drop_index('ix_usage_records_model_id', table_name='usage_records')
    op.drop_index('ix_usage_records_message_id', table_name='usage_records')
    op.drop_index('ix_usage_records_conversation_id', table_name='usage_records')
    op.drop_index('ix_usage_records_user_id', table_name='usage_records')
    op.drop_table('usage_records')
