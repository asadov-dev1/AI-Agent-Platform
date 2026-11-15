"""add outbox delivery tracking

Revision ID: b7c41e9a2d63
Revises: 8a7b3c2d1e5f
Create Date: 2026-10-26

The outbox poller needs to distinguish "never attempted" from "attempted
and failed, safe to retry" and from "permanently failed". ``attempts`` and
``last_error`` make delivery state observable without overloading the
status column, and the composite index supports the poller's
"oldest pending rows first" query without scanning the whole table.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c41e9a2d63'
down_revision: Union[str, None] = '8a7b3c2d1e5f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'outbox',
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
    )
    op.add_column('outbox', sa.Column('last_error', sa.Text(), nullable=True))
    op.create_index(
        'ix_outbox_status_created_at',
        'outbox',
        ['status', 'created_at'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_outbox_status_created_at', table_name='outbox')
    op.drop_column('outbox', 'last_error')
    op.drop_column('outbox', 'attempts')
