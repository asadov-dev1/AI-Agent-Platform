"""project context and agent defaults

Revision ID: b2d4f6a8c0e1
Revises: a1c3e5f7b9d2
Create Date: 2026-12-01

Adds three nullable columns to ``projects``: ``instructions`` (standing
project context given to agents), ``default_agent_id`` and
``default_model`` (used when a message names neither). Additive only:
nullable columns without defaults are a metadata-only change in
PostgreSQL (brief ACCESS EXCLUSIVE lock, no table rewrite). Downgrade
drops the columns and the values stored in them.
"""
import sqlalchemy as sa
from alembic import op

revision = "b2d4f6a8c0e1"
down_revision = "a1c3e5f7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("instructions", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("default_agent_id", sa.String(length=64), nullable=True))
    op.add_column("projects", sa.Column("default_model", sa.String(length=128), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "default_model")
    op.drop_column("projects", "default_agent_id")
    op.drop_column("projects", "instructions")
