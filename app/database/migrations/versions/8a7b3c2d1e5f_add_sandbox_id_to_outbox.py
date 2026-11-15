"""add sandbox_id to outbox for sandbox task dispatch

Revision ID: 8a7b3c2d1e5f
Revises: cb7169dfb163
Create Date: 2026-10-15

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8a7b3c2d1e5f'
down_revision: Union[str, None] = 'cb7169dfb163'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add sandbox_id column with FK to sandboxes.id
    op.add_column('outbox', sa.Column('sandbox_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_outbox_sandbox_id', 'outbox', 'sandboxes', ['sandbox_id'], ['id'], ondelete='CASCADE'
    )
    
    # Make message_id nullable (it was NOT NULL before)
    op.alter_column('outbox', 'message_id', existing_type=sa.Integer(), nullable=True)
    
    # 87d7b7836dcd replaced the old unique index with a named unique
    # constraint; converting it to a partial index starts by dropping the
    # constraint (dropping an index of that name would fail here).
    op.drop_constraint('uq_outbox_message_id_status', 'outbox', type_='unique')
    
    # Create partial unique indexes for message tasks and sandbox tasks
    op.create_index(
        'uq_outbox_message_id_status',
        'outbox',
        ['message_id', 'status'],
        unique=True,
        postgresql_where=sa.text("message_id IS NOT NULL")
    )
    op.create_index(
        'uq_outbox_sandbox_id_status',
        'outbox',
        ['sandbox_id', 'status'],
        unique=True,
        postgresql_where=sa.text("sandbox_id IS NOT NULL")
    )
    
    # Add check constraint: exactly one of message_id or sandbox_id must be set
    op.create_check_constraint(
        'ck_outbox_one_task_ref',
        'outbox',
        '(message_id IS NOT NULL) != (sandbox_id IS NOT NULL)'
    )


def downgrade() -> None:
    # Drop check constraint
    op.drop_constraint('ck_outbox_one_task_ref', 'outbox', type_='check')
    
    # Drop partial unique indexes
    op.drop_index('uq_outbox_sandbox_id_status', table_name='outbox')
    op.drop_index('uq_outbox_message_id_status', table_name='outbox')
    
    # Recreate the original unique constraint (not an index) so the
    # downgrade is the exact inverse of 87d7b7836dcd.
    op.create_unique_constraint(
        'uq_outbox_message_id_status',
        'outbox',
        ['message_id', 'status']
    )
    
    # Make message_id NOT NULL again
    op.alter_column('outbox', 'message_id', existing_type=sa.Integer(), nullable=False)
    
    # Drop FK and sandbox_id column
    op.drop_constraint('fk_outbox_sandbox_id', 'outbox', type_='foreignkey')
    op.drop_column('outbox', 'sandbox_id')
