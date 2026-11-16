"""organization deletion lifecycle: deleted_at / purged_at

Revision ID: a8d2f4b6c9e1
Revises: f7c9e1a3b5d6
Create Date: 2026-11-16

Two additive nullable timestamp columns on ``organizations`` (metadata-only
on PostgreSQL 16, no rewrite, no lock beyond a brief ACCESS EXCLUSIVE).
``deleted_at`` starts the retention window; ``purged_at`` marks a finished
purge. Existing 'deleted' rows are backfilled with their last update time so
they enter the normal retention window. Downgrade drops both columns (the
purge bookkeeping is lost; no organization data is touched).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a8d2f4b6c9e1'
down_revision: Union[str, None] = 'f7c9e1a3b5d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('organizations', sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('organizations', sa.Column('purged_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE organizations SET deleted_at = updated_at WHERE status = 'deleted'")


def downgrade() -> None:
    op.drop_column('organizations', 'purged_at')
    op.drop_column('organizations', 'deleted_at')
