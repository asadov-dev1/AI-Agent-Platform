"""provider management: per-user model preferences

Revision ID: d5f7a9c1e3b2
Revises: c4e6a8b0d2f1
Create Date: 2026-12-01

Adds ``user_model_preferences`` (one row per user: default model and an
optional ordered fallback chain). Additive only: a new, empty table with
a cascading FK to users; no existing table is touched or locked beyond
the FK reference. Downgrade drops the table (preferences are lost; every
user returns to platform defaults).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d5f7a9c1e3b2"
down_revision = "c4e6a8b0d2f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_model_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("default_model", sa.String(128), nullable=True),
        sa.Column("fallback_models", postgresql.JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("user_model_preferences")
