"""marketplace: listing visibility, publisher bio, review abuse reports,
marketplace-managed custom agents

Revision ID: e7b9d1f3a5c6
Revises: d5f7a9c1e3b2
Create Date: 2026-12-02

Additive only. New columns carry server defaults (PostgreSQL 11+ adds
them without a table rewrite); existing listings stay ``public``, which
is how they behave today. ``custom_agents.marketplace_managed`` is
backfilled for agents already materialised by a marketplace install so
their publisher prompt is hidden from the installer and they cannot be
edited out from under the install. Downgrade drops everything added.
"""
import sqlalchemy as sa
from alembic import op

revision = "e7b9d1f3a5c6"
down_revision = "d5f7a9c1e3b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("marketplace_listings", sa.Column(
        "visibility", sa.String(10), nullable=False, server_default="public"))
    op.create_check_constraint(
        "ck_mp_listings_visibility", "marketplace_listings",
        "visibility IN ('public','unlisted','private')")
    op.add_column("marketplace_publishers", sa.Column("bio", sa.String(500), nullable=True))
    op.add_column("marketplace_reviews", sa.Column(
        "hidden", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("marketplace_reviews", sa.Column(
        "report_count", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "marketplace_review_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("review_id", sa.Integer(),
                  sa.ForeignKey("marketplace_reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reporter_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("review_id", "reporter_id", name="uq_mp_review_reports_review_reporter"),
    )
    op.create_index("ix_mp_review_reports_reporter_id", "marketplace_review_reports", ["reporter_id"])
    op.add_column("custom_agents", sa.Column(
        "marketplace_managed", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.execute(
        "UPDATE custom_agents SET marketplace_managed = true WHERE id IN "
        "(SELECT custom_agent_id FROM marketplace_installs WHERE custom_agent_id IS NOT NULL)"
    )


def downgrade() -> None:
    op.drop_column("custom_agents", "marketplace_managed")
    op.drop_index("ix_mp_review_reports_reporter_id", table_name="marketplace_review_reports")
    op.drop_table("marketplace_review_reports")
    op.drop_column("marketplace_reviews", "report_count")
    op.drop_column("marketplace_reviews", "hidden")
    op.drop_column("marketplace_publishers", "bio")
    op.drop_constraint("ck_mp_listings_visibility", "marketplace_listings", type_="check")
    op.drop_column("marketplace_listings", "visibility")
