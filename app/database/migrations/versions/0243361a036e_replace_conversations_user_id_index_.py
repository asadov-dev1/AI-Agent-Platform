"""replace conversations user_id index with composite (user_id, id) for keyset pagination

Revision ID: 0243361a036e
Revises: 22f4fb538a56
Create Date: 2026-10-01 11:29:35.305502

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0243361a036e'
down_revision: Union[str, None] = '22f4fb538a56'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # CONCURRENTLY: build/drop without taking a write lock on a live
    # conversations table. It cannot run inside a transaction, hence the
    # autocommit block. The new index is created BEFORE the old one is
    # dropped so there is never a window without a usable user_id index.
    with op.get_context().autocommit_block():
        op.create_index(
            'ix_conversations_user_id_id',
            'conversations',
            ['user_id', 'id'],
            unique=False,
            postgresql_concurrently=True,
        )
        op.drop_index(
            'ix_conversations_user_id',
            table_name='conversations',
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            'ix_conversations_user_id',
            'conversations',
            ['user_id'],
            unique=False,
            postgresql_concurrently=True,
        )
        op.drop_index(
            'ix_conversations_user_id_id',
            table_name='conversations',
            postgresql_concurrently=True,
        )
