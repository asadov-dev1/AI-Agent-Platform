"""Billing: plans, accounts, subscriptions, checkout, invoices, payments,
adjustments, the usage-meter ledger and marketplace purchase/revenue rows.

Ownership model: a ``BillingAccount`` belongs to exactly one owner -- a
user (individual billing) or an organization (team billing). Subscription
state here is a LOCAL MIRROR of the payment provider's, written only by
the webhook pipeline (app/services/billing_webhook_service.py) and by
server-side lifecycle actions; no client-supplied payment status is ever
stored. Money is integer minor units (cents) + ISO currency, never floats.

Existing accounting is NOT duplicated: tokens/cost stay in
``usage_records`` and chat runs in ``executions``. ``usage_meter_events``
holds only the resources nothing else records (API requests, sandbox
time, ...).
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric,
    String, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

PLAN_KEYS = ("free", "pro", "team", "enterprise")
PLAN_SCOPES = ("individual", "organization")
INTERVALS = ("month", "year")
# Statuses that still entitle the owner to the plan (past_due only within grace).
SUBSCRIPTION_STATUSES = (
    "incomplete", "trialing", "active", "past_due", "unpaid", "canceled", "expired",
)
LIVE_STATUSES = ("incomplete", "trialing", "active", "past_due", "unpaid")
ENTITLED_STATUSES = ("trialing", "active", "past_due")
INVOICE_STATUSES = ("draft", "open", "paid", "void", "uncollectible")
PAYMENT_STATUSES = ("pending", "succeeded", "failed", "refunded", "partially_refunded")
EVENT_STATUSES = ("received", "processed", "failed", "ignored", "dead")
METERS = ("api_requests", "sandbox_seconds", "storage_bytes", "agent_runs", "llm_tokens", "llm_cost_usd")


def _ts():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _upd():
    return mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Plan(Base):
    """A purchasable (or free) tier. ``limits`` keys: monthly_tokens,
    monthly_cost_usd, daily_messages, monthly_agent_runs,
    monthly_sandbox_seconds, storage_bytes, monthly_api_requests. A
    missing/NULL key inherits the platform default; 0 means unlimited
    (the same convention as user quotas)."""

    __tablename__ = "billing_plans"
    __table_args__ = (
        CheckConstraint("scope IN ('individual','organization')", name="ck_billing_plans_scope"),
        CheckConstraint("price_cents_month >= 0 AND price_cents_year >= 0", name="ck_billing_plans_price"),
        CheckConstraint("min_seats >= 1", name="ck_billing_plans_min_seats"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False, server_default="")
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    # Per-seat price for organization plans, flat price for individual ones.
    price_cents_month: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    price_cents_year: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    min_seats: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    max_seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trial_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # False => no self-serve checkout (Free, Enterprise): assigned by an admin.
    self_serve: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    limits: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    features: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # {"month": "price_...", "year": "price_..."} -- provider price ids, not secrets.
    provider_price_ids: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class BillingAccount(Base):
    __tablename__ = "billing_accounts"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NOT NULL AND organization_id IS NULL) OR "
            "(user_id IS NULL AND organization_id IS NOT NULL)",
            name="ck_billing_accounts_one_owner",
        ),
        Index("uq_billing_accounts_user", "user_id", unique=True, postgresql_where=text("user_id IS NOT NULL")),
        Index("uq_billing_accounts_org", "organization_id", unique=True, postgresql_where=text("organization_id IS NOT NULL")),
        Index("uq_billing_accounts_provider_customer", "provider", "provider_customer_id", unique=True,
              postgresql_where=text("provider_customer_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    # Who may manage payment for an organization account (org owner by default).
    billing_owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    billing_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provider_customer_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class Subscription(Base):
    __tablename__ = "billing_subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('incomplete','trialing','active','past_due','unpaid','canceled','expired')",
            name="ck_billing_subscriptions_status",
        ),
        CheckConstraint("interval IN ('month','year')", name="ck_billing_subscriptions_interval"),
        CheckConstraint("seats >= 1", name="ck_billing_subscriptions_seats"),
        # At most ONE live subscription per account.
        Index("uq_billing_subscriptions_live", "account_id", unique=True,
              postgresql_where=text("status IN ('incomplete','trialing','active','past_due','unpaid')")),
        Index("uq_billing_subscriptions_provider_id", "provider", "provider_subscription_id", unique=True,
              postgresql_where=text("provider_subscription_id IS NOT NULL")),
        Index("ix_billing_subscriptions_period_end", "current_period_end"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    plan_id: Mapped[int] = mapped_column(ForeignKey("billing_plans.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    interval: Mapped[str] = mapped_column(String(8), nullable=False, server_default="month")
    seats: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # 'stripe' | 'test' | 'manual' (admin-assigned, invoiced offline)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_subscription_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trial_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A scheduled downgrade: applied locally when the paid period ends.
    pending_plan_id: Mapped[int | None] = mapped_column(ForeignKey("billing_plans.id", ondelete="SET NULL"), nullable=True)
    pending_interval: Mapped[str | None] = mapped_column(String(8), nullable=True)
    pending_seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Provider timestamp of the newest event applied: older ones are ignored.
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class Checkout(Base):
    """A checkout session WE created. A provider confirmation is honoured
    only if it matches one of these rows -- payment state is never
    inferred from client input."""

    __tablename__ = "billing_checkouts"
    __table_args__ = (
        CheckConstraint("kind IN ('subscription','purchase','listing_sub')", name="ck_billing_checkouts_kind"),
        CheckConstraint("status IN ('open','completed','expired')", name="ck_billing_checkouts_status"),
        UniqueConstraint("provider", "provider_session_id", name="uq_billing_checkouts_session"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("billing_plans.id", ondelete="SET NULL"), nullable=True)
    interval: Mapped[str | None] = mapped_column(String(8), nullable=True)
    seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("marketplace_listings.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_session_id: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="open")
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BillingEvent(Base):
    """Webhook inbox. UNIQUE (provider, provider_event_id) makes delivery
    idempotent; ``status``/``attempts``/``next_retry_at`` drive retries."""

    __tablename__ = "billing_events"
    __table_args__ = (
        CheckConstraint("status IN ('received','processed','failed','ignored','dead')", name="ck_billing_events_status"),
        UniqueConstraint("provider", "provider_event_id", name="uq_billing_events_provider_event"),
        Index("ix_billing_events_retry", "status", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="received")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime] = _ts()
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Invoice(Base):
    __tablename__ = "billing_invoices"
    __table_args__ = (
        CheckConstraint("status IN ('draft','open','paid','void','uncollectible')", name="ck_billing_invoices_status"),
        UniqueConstraint("provider", "provider_invoice_id", name="uq_billing_invoices_provider_id"),
        Index("ix_billing_invoices_account_created", "account_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    subscription_id: Mapped[int | None] = mapped_column(ForeignKey("billing_subscriptions.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_invoice_id: Mapped[str] = mapped_column(String(80), nullable=False)
    number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    subtotal_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    tax_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    total_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    amount_paid_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    amount_refunded_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lines: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    hosted_invoice_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pdf_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class Payment(Base):
    __tablename__ = "billing_payments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','succeeded','failed','refunded','partially_refunded')", name="ck_billing_payments_status"
        ),
        UniqueConstraint("provider", "provider_payment_id", name="uq_billing_payments_provider_id"),
        Index("ix_billing_payments_account_created", "account_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("billing_invoices.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_payment_id: Mapped[str] = mapped_column(String(80), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_refunded_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class Adjustment(Base):
    """An administrator's refund / credit / manual adjustment. Always
    attributed (``actor_user_id``) and mirrored in the audit log."""

    __tablename__ = "billing_adjustments"
    __table_args__ = (
        CheckConstraint("kind IN ('refund','credit','adjustment')", name="ck_billing_adjustments_kind"),
        CheckConstraint("amount_cents > 0", name="ck_billing_adjustments_amount"),
        CheckConstraint("status IN ('pending','completed','failed')", name="ck_billing_adjustments_status"),
        UniqueConstraint("idempotency_key", name="uq_billing_adjustments_idem"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("billing_payments.id", ondelete="SET NULL"), nullable=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("billing_invoices.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    provider_refund_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts()


class UsageMeterEvent(Base):
    """Durable, idempotent ledger of billable resources not recorded
    elsewhere. ``idempotency_key`` is UNIQUE: a retried task or a
    redelivered event is a no-op, so nothing is ever counted twice.
    Aggregated counters (API requests per hour) use a deterministic key
    and ``accumulate`` to add into one row."""

    __tablename__ = "usage_meter_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_usage_meter_events_idem"),
        Index("ix_usage_meter_owner_meter_time", "user_id", "meter", "occurred_at"),
        Index("ix_usage_meter_org_meter_time", "organization_id", "meter", "occurred_at"),
        CheckConstraint("quantity >= 0", name="ck_usage_meter_events_quantity"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True)
    meter: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_metadata: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class MarketplacePurchase(Base):
    """A user's purchase of a paid marketplace listing. ``completed`` is set
    only by the verified webhook pipeline; it unlocks installation."""

    __tablename__ = "marketplace_purchases"
    __table_args__ = (
        CheckConstraint("status IN ('pending','completed','refunded')", name="ck_mp_purchases_status"),
        # One live (pending/completed) purchase per user+listing.
        Index("uq_mp_purchases_live", "user_id", "listing_id", unique=True,
              postgresql_where=text("status IN ('pending','completed')")),
        Index("ix_mp_purchases_listing", "listing_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    listing_id: Mapped[int] = mapped_column(ForeignKey("marketplace_listings.id", ondelete="RESTRICT"), nullable=False)
    checkout_id: Mapped[int | None] = mapped_column(ForeignKey("billing_checkouts.id", ondelete="SET NULL"), nullable=True)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("billing_payments.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    # Snapshot of the price at purchase time: later listing edits never rewrite it.
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    created_at: Mapped[datetime] = _ts()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MarketplaceSubscription(Base):
    """A user's recurring subscription to a ``subscription`` listing. A
    LOCAL MIRROR of the provider subscription, written only by the webhook
    pipeline and by server-side lifecycle actions. Price, currency and
    interval are snapshotted at checkout: later listing edits never
    reprice an existing subscriber."""

    __tablename__ = "marketplace_subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('incomplete','trialing','active','past_due','unpaid','canceled','expired')",
            name="ck_mp_subscriptions_status"),
        CheckConstraint("interval IN ('month','year')", name="ck_mp_subscriptions_interval"),
        CheckConstraint("amount_cents > 0", name="ck_mp_subscriptions_amount"),
        UniqueConstraint("provider", "provider_subscription_id", name="uq_mp_subscriptions_provider_id"),
        Index("uq_mp_subscriptions_live", "user_id", "listing_id", unique=True,
              postgresql_where=text("status IN ('incomplete','trialing','active','past_due','unpaid')")),
        Index("ix_mp_subscriptions_listing", "listing_id", "status"),
        Index("ix_mp_subscriptions_account", "account_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    listing_id: Mapped[int] = mapped_column(ForeignKey("marketplace_listings.id", ondelete="RESTRICT"), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("billing_accounts.id", ondelete="CASCADE"), nullable=False)
    checkout_id: Mapped[int | None] = mapped_column(ForeignKey("billing_checkouts.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_subscription_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="incomplete")
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    trial_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trial_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _upd()


class PublisherRevenueEntry(Base):
    """Revenue ATTRIBUTION only. Entries are ``accrued`` (or ``reversed``
    on refund). There is deliberately no 'paid' state and no payout code:
    payouts stay disabled until a payout provider and tax/KYC onboarding
    exist."""

    __tablename__ = "marketplace_revenue_entries"
    __table_args__ = (
        CheckConstraint("status IN ('accrued','reversed')", name="ck_mp_revenue_status"),
        CheckConstraint("gross_cents >= 0 AND fee_cents >= 0 AND net_cents >= 0", name="ck_mp_revenue_amounts"),
        UniqueConstraint("purchase_id", name="uq_mp_revenue_purchase"),
        UniqueConstraint("invoice_id", name="uq_mp_revenue_invoice"),
        CheckConstraint(
            "(purchase_id IS NOT NULL AND subscription_id IS NULL AND invoice_id IS NULL) OR "
            "(purchase_id IS NULL AND subscription_id IS NOT NULL AND invoice_id IS NOT NULL)",
            name="ck_mp_revenue_source"),
        Index("ix_mp_revenue_publisher", "publisher_id", "created_at"),
        Index("ix_mp_revenue_subscription", "subscription_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    publisher_id: Mapped[int] = mapped_column(ForeignKey("marketplace_publishers.id", ondelete="RESTRICT"), nullable=False)
    listing_id: Mapped[int] = mapped_column(ForeignKey("marketplace_listings.id", ondelete="RESTRICT"), nullable=False)
    # Exactly one source: a one-time purchase, or one paid subscription invoice.
    purchase_id: Mapped[int | None] = mapped_column(ForeignKey("marketplace_purchases.id", ondelete="RESTRICT"), nullable=True)
    subscription_id: Mapped[int | None] = mapped_column(
        ForeignKey("marketplace_subscriptions.id", ondelete="RESTRICT"), nullable=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("billing_invoices.id", ondelete="RESTRICT"), nullable=True)
    gross_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    net_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="USD")
    fee_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="accrued")
    created_at: Mapped[datetime] = _ts()
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
