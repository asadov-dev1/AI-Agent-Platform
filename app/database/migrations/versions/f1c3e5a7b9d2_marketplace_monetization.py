"""marketplace monetization: recurring subscription listings, trials,
marketplace subscriptions and invoice-linked publisher revenue

Revision ID: f1c3e5a7b9d2
Revises: e7b9d1f3a5c6
Create Date: 2026-12-02

Additive. ``marketplace_listings.pricing_model`` is widened from
varchar(8) to varchar(16) (a metadata-only change in PostgreSQL) so it
can hold ``subscription``; existing ``free``/``paid`` rows keep their
meaning (``paid`` = one-time purchase). New listing columns default to
NULL/0, which is exactly what existing rows satisfy under the new check
constraint. ``marketplace_revenue_entries.purchase_id`` becomes nullable
so an entry can instead point at a paid subscription invoice; existing
entries all have a purchase and satisfy the new one-source check.
``billing_checkouts.kind`` accepts ``listing_sub`` (a marketplace listing subscription).

Downgrade refuses to run while subscription listings or subscription
revenue exist (it would have to delete billing history); otherwise it
reverses every change.
"""
import sqlalchemy as sa
from alembic import op

revision = "f1c3e5a7b9d2"
down_revision = "e7b9d1f3a5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("marketplace_listings", "pricing_model", type_=sa.String(16), existing_type=sa.String(8),
                    existing_nullable=False)
    op.add_column("marketplace_listings", sa.Column("billing_interval", sa.String(8), nullable=True))
    op.add_column("marketplace_listings", sa.Column("trial_days", sa.Integer(), nullable=False, server_default="0"))
    op.drop_constraint("ck_mp_listings_pricing", "marketplace_listings", type_="check")
    op.create_check_constraint("ck_mp_listings_pricing", "marketplace_listings",
                               "pricing_model IN ('free','paid','subscription')")
    op.drop_constraint("ck_mp_listings_price_consistent", "marketplace_listings", type_="check")
    op.create_check_constraint(
        "ck_mp_listings_price_consistent", "marketplace_listings",
        "(pricing_model = 'free' AND price_cents = 0 AND billing_interval IS NULL AND trial_days = 0) OR "
        "(pricing_model = 'paid' AND price_cents > 0 AND billing_interval IS NULL AND trial_days = 0) OR "
        "(pricing_model = 'subscription' AND price_cents > 0 AND billing_interval IN ('month','year') "
        "AND trial_days BETWEEN 0 AND 90)")

    op.drop_constraint("ck_billing_checkouts_kind", "billing_checkouts", type_="check")
    op.create_check_constraint("ck_billing_checkouts_kind", "billing_checkouts",
                               "kind IN ('subscription','purchase','listing_sub')")

    op.create_table(
        "marketplace_subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("listing_id", sa.Integer(), sa.ForeignKey("marketplace_listings.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("checkout_id", sa.Integer(), sa.ForeignKey("billing_checkouts.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_subscription_id", sa.String(120), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="incomplete"),
        sa.Column("interval", sa.String(8), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
        sa.Column("trial_days", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("past_due_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('incomplete','trialing','active','past_due','unpaid','canceled','expired')",
            name="ck_mp_subscriptions_status"),
        sa.CheckConstraint("interval IN ('month','year')", name="ck_mp_subscriptions_interval"),
        sa.CheckConstraint("amount_cents > 0", name="ck_mp_subscriptions_amount"),
        sa.UniqueConstraint("provider", "provider_subscription_id", name="uq_mp_subscriptions_provider_id"),
    )
    op.create_index("uq_mp_subscriptions_live", "marketplace_subscriptions", ["user_id", "listing_id"], unique=True,
                    postgresql_where=sa.text("status IN ('incomplete','trialing','active','past_due','unpaid')"))
    op.create_index("ix_mp_subscriptions_listing", "marketplace_subscriptions", ["listing_id", "status"])
    op.create_index("ix_mp_subscriptions_account", "marketplace_subscriptions", ["account_id"])

    op.alter_column("marketplace_revenue_entries", "purchase_id", nullable=True, existing_type=sa.Integer())
    op.add_column("marketplace_revenue_entries", sa.Column(
        "subscription_id", sa.Integer(), sa.ForeignKey("marketplace_subscriptions.id", ondelete="RESTRICT"),
        nullable=True))
    op.add_column("marketplace_revenue_entries", sa.Column(
        "invoice_id", sa.Integer(), sa.ForeignKey("billing_invoices.id", ondelete="RESTRICT"), nullable=True))
    op.create_unique_constraint("uq_mp_revenue_invoice", "marketplace_revenue_entries", ["invoice_id"])
    op.create_index("ix_mp_revenue_subscription", "marketplace_revenue_entries", ["subscription_id"])
    op.create_check_constraint(
        "ck_mp_revenue_source", "marketplace_revenue_entries",
        "(purchase_id IS NOT NULL AND subscription_id IS NULL AND invoice_id IS NULL) OR "
        "(purchase_id IS NULL AND subscription_id IS NOT NULL AND invoice_id IS NOT NULL)")


def downgrade() -> None:
    bind = op.get_bind()
    blocking = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM marketplace_listings WHERE pricing_model = 'subscription') + "
        "(SELECT count(*) FROM marketplace_subscriptions) + "
        "(SELECT count(*) FROM billing_checkouts WHERE kind = 'listing_sub')"
    )).scalar()
    if blocking:
        raise RuntimeError("Refusing to downgrade: marketplace subscription data exists and would be lost")
    op.drop_constraint("ck_mp_revenue_source", "marketplace_revenue_entries", type_="check")
    op.drop_index("ix_mp_revenue_subscription", table_name="marketplace_revenue_entries")
    op.drop_constraint("uq_mp_revenue_invoice", "marketplace_revenue_entries", type_="unique")
    op.drop_column("marketplace_revenue_entries", "invoice_id")
    op.drop_column("marketplace_revenue_entries", "subscription_id")
    op.alter_column("marketplace_revenue_entries", "purchase_id", nullable=False, existing_type=sa.Integer())
    op.drop_index("ix_mp_subscriptions_account", table_name="marketplace_subscriptions")
    op.drop_index("ix_mp_subscriptions_listing", table_name="marketplace_subscriptions")
    op.drop_index("uq_mp_subscriptions_live", table_name="marketplace_subscriptions")
    op.drop_table("marketplace_subscriptions")
    op.drop_constraint("ck_billing_checkouts_kind", "billing_checkouts", type_="check")
    op.create_check_constraint("ck_billing_checkouts_kind", "billing_checkouts", "kind IN ('subscription','purchase')")
    op.drop_constraint("ck_mp_listings_price_consistent", "marketplace_listings", type_="check")
    op.create_check_constraint(
        "ck_mp_listings_price_consistent", "marketplace_listings",
        "(pricing_model = 'free' AND price_cents = 0) OR (pricing_model = 'paid' AND price_cents > 0)")
    op.drop_constraint("ck_mp_listings_pricing", "marketplace_listings", type_="check")
    op.create_check_constraint("ck_mp_listings_pricing", "marketplace_listings", "pricing_model IN ('free','paid')")
    op.drop_column("marketplace_listings", "trial_days")
    op.drop_column("marketplace_listings", "billing_interval")
    op.alter_column("marketplace_listings", "pricing_model", type_=sa.String(8), existing_type=sa.String(16),
                    existing_nullable=False)
