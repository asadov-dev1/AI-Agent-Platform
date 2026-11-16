"""Billing: plans, accounts, subscriptions, checkout, webhook inbox, invoices,
payments, adjustments, usage-meter ledger, marketplace purchases and revenue
attribution. Additive only (new tables); seeds the four plans.

Downgrade drops the new tables (data loss for billing records only).

Revision ID: b9e2a4c6d8f0
Revises: a8d2f4b6c9e1
Create Date: 2026-11-16 22:05:45.228114

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'b9e2a4c6d8f0'
down_revision: Union[str, None] = 'a8d2f4b6c9e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('billing_events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('provider', sa.String(length=16), nullable=False),
    sa.Column('provider_event_id', sa.String(length=120), nullable=False),
    sa.Column('event_type', sa.String(length=80), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='received', nullable=False),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('last_error', sa.String(length=500), nullable=True),
    sa.Column('next_retry_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('received','processed','failed','ignored','dead')", name='ck_billing_events_status'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider', 'provider_event_id', name='uq_billing_events_provider_event')
    )
    op.create_index('ix_billing_events_retry', 'billing_events', ['status', 'next_retry_at'], unique=False)
    op.create_table('billing_plans',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('key', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('description', sa.String(length=400), server_default='', nullable=False),
    sa.Column('scope', sa.String(length=16), nullable=False),
    sa.Column('price_cents_month', sa.Integer(), server_default='0', nullable=False),
    sa.Column('price_cents_year', sa.Integer(), server_default='0', nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('min_seats', sa.Integer(), server_default='1', nullable=False),
    sa.Column('max_seats', sa.Integer(), nullable=True),
    sa.Column('trial_days', sa.Integer(), server_default='0', nullable=False),
    sa.Column('self_serve', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('limits', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('features', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('provider_price_ids', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('sort_order', sa.Integer(), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("scope IN ('individual','organization')", name='ck_billing_plans_scope'),
    sa.CheckConstraint('min_seats >= 1', name='ck_billing_plans_min_seats'),
    sa.CheckConstraint('price_cents_month >= 0 AND price_cents_year >= 0', name='ck_billing_plans_price'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key')
    )
    op.create_table('billing_accounts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('organization_id', sa.Integer(), nullable=True),
    sa.Column('billing_owner_user_id', sa.Integer(), nullable=True),
    sa.Column('billing_email', sa.String(length=254), nullable=True),
    sa.Column('provider', sa.String(length=16), nullable=True),
    sa.Column('provider_customer_id', sa.String(length=80), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('(user_id IS NOT NULL AND organization_id IS NULL) OR (user_id IS NULL AND organization_id IS NOT NULL)', name='ck_billing_accounts_one_owner'),
    sa.ForeignKeyConstraint(['billing_owner_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('uq_billing_accounts_org', 'billing_accounts', ['organization_id'], unique=True, postgresql_where=sa.text('organization_id IS NOT NULL'))
    op.create_index('uq_billing_accounts_provider_customer', 'billing_accounts', ['provider', 'provider_customer_id'], unique=True, postgresql_where=sa.text('provider_customer_id IS NOT NULL'))
    op.create_index('uq_billing_accounts_user', 'billing_accounts', ['user_id'], unique=True, postgresql_where=sa.text('user_id IS NOT NULL'))
    op.create_table('usage_meter_events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('organization_id', sa.Integer(), nullable=True),
    sa.Column('meter', sa.String(length=32), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=20, scale=6), nullable=False),
    sa.Column('idempotency_key', sa.String(length=160), nullable=False),
    sa.Column('resource_type', sa.String(length=32), nullable=True),
    sa.Column('resource_id', sa.String(length=64), nullable=True),
    sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('quantity >= 0', name='ck_usage_meter_events_quantity'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('idempotency_key', name='uq_usage_meter_events_idem')
    )
    op.create_index('ix_usage_meter_org_meter_time', 'usage_meter_events', ['organization_id', 'meter', 'occurred_at'], unique=False)
    op.create_index('ix_usage_meter_owner_meter_time', 'usage_meter_events', ['user_id', 'meter', 'occurred_at'], unique=False)
    op.create_table('billing_checkouts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=True),
    sa.Column('interval', sa.String(length=8), nullable=True),
    sa.Column('seats', sa.Integer(), nullable=True),
    sa.Column('listing_id', sa.Integer(), nullable=True),
    sa.Column('provider', sa.String(length=16), nullable=False),
    sa.Column('provider_session_id', sa.String(length=120), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='open', nullable=False),
    sa.Column('requested_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind IN ('subscription','purchase')", name='ck_billing_checkouts_kind'),
    sa.CheckConstraint("status IN ('open','completed','expired')", name='ck_billing_checkouts_status'),
    sa.ForeignKeyConstraint(['account_id'], ['billing_accounts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['plan_id'], ['billing_plans.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['requested_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider', 'provider_session_id', name='uq_billing_checkouts_session')
    )
    op.create_table('billing_subscriptions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('interval', sa.String(length=8), server_default='month', nullable=False),
    sa.Column('seats', sa.Integer(), server_default='1', nullable=False),
    sa.Column('provider', sa.String(length=16), nullable=False),
    sa.Column('provider_subscription_id', sa.String(length=80), nullable=True),
    sa.Column('current_period_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('current_period_end', sa.DateTime(timezone=True), nullable=True),
    sa.Column('trial_end', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancel_at_period_end', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('canceled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('past_due_since', sa.DateTime(timezone=True), nullable=True),
    sa.Column('pending_plan_id', sa.Integer(), nullable=True),
    sa.Column('pending_interval', sa.String(length=8), nullable=True),
    sa.Column('pending_seats', sa.Integer(), nullable=True),
    sa.Column('last_event_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("interval IN ('month','year')", name='ck_billing_subscriptions_interval'),
    sa.CheckConstraint("status IN ('incomplete','trialing','active','past_due','unpaid','canceled','expired')", name='ck_billing_subscriptions_status'),
    sa.CheckConstraint('seats >= 1', name='ck_billing_subscriptions_seats'),
    sa.ForeignKeyConstraint(['account_id'], ['billing_accounts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['pending_plan_id'], ['billing_plans.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['plan_id'], ['billing_plans.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_billing_subscriptions_period_end', 'billing_subscriptions', ['current_period_end'], unique=False)
    op.create_index('uq_billing_subscriptions_live', 'billing_subscriptions', ['account_id'], unique=True, postgresql_where=sa.text("status IN ('incomplete','trialing','active','past_due','unpaid')"))
    op.create_index('uq_billing_subscriptions_provider_id', 'billing_subscriptions', ['provider', 'provider_subscription_id'], unique=True, postgresql_where=sa.text('provider_subscription_id IS NOT NULL'))
    op.create_table('billing_invoices',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('subscription_id', sa.Integer(), nullable=True),
    sa.Column('provider', sa.String(length=16), nullable=False),
    sa.Column('provider_invoice_id', sa.String(length=80), nullable=False),
    sa.Column('number', sa.String(length=64), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('subtotal_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('tax_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('total_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('amount_paid_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('amount_refunded_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('period_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('period_end', sa.DateTime(timezone=True), nullable=True),
    sa.Column('lines', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('hosted_invoice_url', sa.String(length=500), nullable=True),
    sa.Column('pdf_url', sa.String(length=500), nullable=True),
    sa.Column('issued_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('draft','open','paid','void','uncollectible')", name='ck_billing_invoices_status'),
    sa.ForeignKeyConstraint(['account_id'], ['billing_accounts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['subscription_id'], ['billing_subscriptions.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider', 'provider_invoice_id', name='uq_billing_invoices_provider_id')
    )
    op.create_index('ix_billing_invoices_account_created', 'billing_invoices', ['account_id', 'created_at'], unique=False)
    op.create_table('billing_payments',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('invoice_id', sa.Integer(), nullable=True),
    sa.Column('provider', sa.String(length=16), nullable=False),
    sa.Column('provider_payment_id', sa.String(length=80), nullable=False),
    sa.Column('amount_cents', sa.BigInteger(), nullable=False),
    sa.Column('amount_refunded_cents', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('failure_code', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending','succeeded','failed','refunded','partially_refunded')", name='ck_billing_payments_status'),
    sa.ForeignKeyConstraint(['account_id'], ['billing_accounts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['invoice_id'], ['billing_invoices.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider', 'provider_payment_id', name='uq_billing_payments_provider_id')
    )
    op.create_index('ix_billing_payments_account_created', 'billing_payments', ['account_id', 'created_at'], unique=False)
    op.create_table('billing_adjustments',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('payment_id', sa.Integer(), nullable=True),
    sa.Column('invoice_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=12), nullable=False),
    sa.Column('amount_cents', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='pending', nullable=False),
    sa.Column('provider_refund_id', sa.String(length=80), nullable=True),
    sa.Column('idempotency_key', sa.String(length=80), nullable=False),
    sa.Column('actor_user_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('refund','credit','adjustment')", name='ck_billing_adjustments_kind'),
    sa.CheckConstraint("status IN ('pending','completed','failed')", name='ck_billing_adjustments_status'),
    sa.CheckConstraint('amount_cents > 0', name='ck_billing_adjustments_amount'),
    sa.ForeignKeyConstraint(['account_id'], ['billing_accounts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['invoice_id'], ['billing_invoices.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['payment_id'], ['billing_payments.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('idempotency_key', name='uq_billing_adjustments_idem')
    )
    op.create_table('marketplace_purchases',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('listing_id', sa.Integer(), nullable=False),
    sa.Column('checkout_id', sa.Integer(), nullable=True),
    sa.Column('payment_id', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=12), server_default='pending', nullable=False),
    sa.Column('amount_cents', sa.Integer(), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('pending','completed','refunded')", name='ck_mp_purchases_status'),
    sa.ForeignKeyConstraint(['checkout_id'], ['billing_checkouts.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['payment_id'], ['billing_payments.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_mp_purchases_listing', 'marketplace_purchases', ['listing_id'], unique=False)
    op.create_index('uq_mp_purchases_live', 'marketplace_purchases', ['user_id', 'listing_id'], unique=True, postgresql_where=sa.text("status IN ('pending','completed')"))
    op.create_table('marketplace_revenue_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('publisher_id', sa.Integer(), nullable=False),
    sa.Column('listing_id', sa.Integer(), nullable=False),
    sa.Column('purchase_id', sa.Integer(), nullable=False),
    sa.Column('gross_cents', sa.Integer(), nullable=False),
    sa.Column('fee_cents', sa.Integer(), nullable=False),
    sa.Column('net_cents', sa.Integer(), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
    sa.Column('fee_bps', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='accrued', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('accrued','reversed')", name='ck_mp_revenue_status'),
    sa.CheckConstraint('gross_cents >= 0 AND fee_cents >= 0 AND net_cents >= 0', name='ck_mp_revenue_amounts'),
    sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['publisher_id'], ['marketplace_publishers.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['purchase_id'], ['marketplace_purchases.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('purchase_id', name='uq_mp_revenue_purchase')
    )
    op.create_index('ix_mp_revenue_publisher', 'marketplace_revenue_entries', ['publisher_id', 'created_at'], unique=False)

    plans = sa.table(
        "billing_plans",
        sa.column("key", sa.String), sa.column("name", sa.String), sa.column("description", sa.String),
        sa.column("scope", sa.String), sa.column("price_cents_month", sa.Integer),
        sa.column("price_cents_year", sa.Integer), sa.column("min_seats", sa.Integer),
        sa.column("max_seats", sa.Integer), sa.column("trial_days", sa.Integer),
        sa.column("self_serve", sa.Boolean), sa.column("limits", postgresql.JSONB),
        sa.column("features", postgresql.JSONB), sa.column("sort_order", sa.Integer),
    )
    # Starting values -- every limit/price is editable by an administrator.
    # Free carries NO limits: it inherits the platform defaults, so existing
    # free-user behaviour is unchanged. 0 = unlimited.
    op.bulk_insert(plans, [
        {"key": "free", "name": "Free", "description": "Core platform access with platform-default limits.",
         "scope": "individual", "price_cents_month": 0, "price_cents_year": 0, "min_seats": 1,
         "max_seats": None, "trial_days": 0, "self_serve": False, "limits": {},
         "features": {}, "sort_order": 0},
        {"key": "pro", "name": "Pro", "description": "Higher limits for individual power users.",
         "scope": "individual", "price_cents_month": 2000, "price_cents_year": 20000, "min_seats": 1,
         "max_seats": 1, "trial_days": 0, "self_serve": True,
         "limits": {"monthly_tokens": 5000000, "monthly_cost_usd": 50, "daily_messages": 500,
                    "monthly_agent_runs": 5000, "monthly_sandbox_seconds": 36000,
                    "storage_bytes": 10737418240, "monthly_api_requests": 50000},
         "features": {"priority_support": True},
         "sort_order": 10},
        {"key": "team", "name": "Team", "description": "Per-seat plan for organizations with shared limits.",
         "scope": "organization", "price_cents_month": 3000, "price_cents_year": 30000, "min_seats": 2,
         "max_seats": 100, "trial_days": 0, "self_serve": True,
         "limits": {"monthly_tokens": 20000000, "monthly_cost_usd": 200, "daily_messages": 2000,
                    "monthly_agent_runs": 20000, "monthly_sandbox_seconds": 180000,
                    "storage_bytes": 107374182400, "monthly_api_requests": 250000},
         "features": {"priority_support": True, "audit_export": True},
         "sort_order": 20},
        {"key": "enterprise", "name": "Enterprise", "description": "Custom limits, SSO and invoiced billing. Contact sales.",
         "scope": "organization", "price_cents_month": 0, "price_cents_year": 0, "min_seats": 1,
         "max_seats": None, "trial_days": 0, "self_serve": False,
         "limits": {"monthly_tokens": 0, "monthly_cost_usd": 0, "daily_messages": 0,
                    "monthly_agent_runs": 0, "monthly_sandbox_seconds": 0, "storage_bytes": 0,
                    "monthly_api_requests": 0},
         "features": {"priority_support": True, "audit_export": True, "sso": True},
         "sort_order": 30},
    ])


def downgrade() -> None:
    op.drop_index('ix_mp_revenue_publisher', table_name='marketplace_revenue_entries')
    op.drop_table('marketplace_revenue_entries')
    op.drop_index('uq_mp_purchases_live', table_name='marketplace_purchases', postgresql_where=sa.text("status IN ('pending','completed')"))
    op.drop_index('ix_mp_purchases_listing', table_name='marketplace_purchases')
    op.drop_table('marketplace_purchases')
    op.drop_table('billing_adjustments')
    op.drop_index('ix_billing_payments_account_created', table_name='billing_payments')
    op.drop_table('billing_payments')
    op.drop_index('ix_billing_invoices_account_created', table_name='billing_invoices')
    op.drop_table('billing_invoices')
    op.drop_index('uq_billing_subscriptions_provider_id', table_name='billing_subscriptions', postgresql_where=sa.text('provider_subscription_id IS NOT NULL'))
    op.drop_index('uq_billing_subscriptions_live', table_name='billing_subscriptions', postgresql_where=sa.text("status IN ('incomplete','trialing','active','past_due','unpaid')"))
    op.drop_index('ix_billing_subscriptions_period_end', table_name='billing_subscriptions')
    op.drop_table('billing_subscriptions')
    op.drop_table('billing_checkouts')
    op.drop_index('ix_usage_meter_owner_meter_time', table_name='usage_meter_events')
    op.drop_index('ix_usage_meter_org_meter_time', table_name='usage_meter_events')
    op.drop_table('usage_meter_events')
    op.drop_index('uq_billing_accounts_user', table_name='billing_accounts', postgresql_where=sa.text('user_id IS NOT NULL'))
    op.drop_index('uq_billing_accounts_provider_customer', table_name='billing_accounts', postgresql_where=sa.text('provider_customer_id IS NOT NULL'))
    op.drop_index('uq_billing_accounts_org', table_name='billing_accounts', postgresql_where=sa.text('organization_id IS NOT NULL'))
    op.drop_table('billing_accounts')
    op.drop_table('billing_plans')
    op.drop_index('ix_billing_events_retry', table_name='billing_events')
    op.drop_table('billing_events')
