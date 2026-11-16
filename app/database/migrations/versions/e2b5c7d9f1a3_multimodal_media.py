"""multimodal media: media_assets, media_preferences

Revision ID: e2b5c7d9f1a3
Revises: d1a4b6c8e0f2
Create Date: 2026-11-16

New tables only; no existing table is altered, so older application
versions are unaffected and downgrade simply drops them (derived media
data only -- uploaded files and their rows are untouched).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e2b5c7d9f1a3"
down_revision = "d1a4b6c8e0f2"
branch_labels = None
depends_on = None

_TS = lambda: sa.DateTime(timezone=True)  # noqa: E731


def upgrade() -> None:
    op.create_table(
        "media_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("file_id", sa.Integer(), sa.ForeignKey("project_files.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("language", sa.String(16), nullable=True),
        sa.Column("transcript", sa.Text(), nullable=True),
        sa.Column("segments", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("frames", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("source_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", _TS(), server_default=sa.func.now(), nullable=False),
        sa.Column("processed_at", _TS(), nullable=True),
        sa.CheckConstraint("kind IN ('image','audio','video')", name="ck_media_assets_kind"),
        sa.CheckConstraint("status IN ('pending','processing','ready','failed','skipped')", name="ck_media_assets_status"),
    )
    op.create_index("ix_media_assets_user_id_created_at", "media_assets", ["user_id", "created_at"])
    op.create_table(
        "media_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("allow_external_processing", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("delete_source_after_processing", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("tts_voice", sa.String(40), nullable=True),
        sa.Column("updated_at", _TS(), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("media_preferences")
    op.drop_index("ix_media_assets_user_id_created_at", table_name="media_assets")
    op.drop_table("media_assets")
