from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Interval = Literal["month", "year"]


class PlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    key: str
    name: str
    description: str
    scope: str
    price_cents_month: int
    price_cents_year: int
    currency: str
    min_seats: int
    max_seats: int | None
    trial_days: int
    self_serve: bool
    limits: dict
    features: dict
    purchasable: bool = False  # self-serve AND a price is configured for the active provider


class MeterLineResponse(BaseModel):
    meter: str
    label: str
    used: Decimal
    limit: Decimal | None
    unit: str
    window: str
    exceeded: bool


class SubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    plan_key: str
    status: str
    interval: str
    seats: int
    provider: str
    current_period_start: datetime | None
    current_period_end: datetime | None
    trial_end: datetime | None
    cancel_at_period_end: bool
    canceled_at: datetime | None
    pending_plan_key: str | None = None
    pending_interval: str | None = None
    pending_seats: int | None = None


class BillingOverviewResponse(BaseModel):
    plan: PlanResponse | None
    source: str  # subscription | free | unbilled
    subscription: SubscriptionResponse | None
    seats_in_use: int | None = None
    billing_owner_user_id: int | None = None
    billing_email: str | None = None
    provider: str  # configured provider: disabled | test | stripe
    usage: list[MeterLineResponse]


class CheckoutRequest(BaseModel):
    plan_key: str = Field(min_length=2, max_length=32)
    interval: Interval = "month"
    seats: int | None = Field(default=None, ge=1, le=10_000)


class ChangePlanRequest(CheckoutRequest):
    pass


class CancelRequest(BaseModel):
    immediately: bool = False


class CheckoutResponse(BaseModel):
    checkout_id: int
    url: str
    provider: str


class UrlResponse(BaseModel):
    url: str


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    number: str | None
    status: str
    currency: str
    subtotal_cents: int
    tax_cents: int
    total_cents: int
    amount_paid_cents: int
    amount_refunded_cents: int
    period_start: datetime | None
    period_end: datetime | None
    lines: list
    hosted_invoice_url: str | None
    issued_at: datetime | None
    paid_at: datetime | None
    created_at: datetime


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    invoice_id: int | None
    amount_cents: int
    amount_refunded_cents: int
    currency: str
    status: str
    failure_code: str | None
    created_at: datetime


class BillingOwnerRequest(BaseModel):
    user_id: int = Field(ge=1)


class TestCompleteRequest(BaseModel):
    session_id: str = Field(min_length=3, max_length=120)


# ----- admin ------------------------------------------------------------

class PlanUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=400)
    price_cents_month: int | None = Field(default=None, ge=0, le=100_000_00)
    price_cents_year: int | None = Field(default=None, ge=0, le=1_000_000_00)
    min_seats: int | None = Field(default=None, ge=1, le=10_000)
    max_seats: int | None = Field(default=None, ge=1, le=100_000)
    trial_days: int | None = Field(default=None, ge=0, le=90)
    self_serve: bool | None = None
    is_active: bool | None = None
    limits: dict | None = None
    features: dict | None = None
    provider_price_ids: dict | None = None


class GrantSubscriptionRequest(BaseModel):
    user_id: int | None = Field(default=None, ge=1)
    organization_id: int | None = Field(default=None, ge=1)
    plan_key: str = Field(min_length=2, max_length=32)
    interval: Interval = "month"
    seats: int | None = Field(default=None, ge=1, le=100_000)
    period_end: datetime | None = None
    reason: str = Field(min_length=3, max_length=300)


class AdminCancelRequest(BaseModel):
    immediately: bool = False
    reason: str = Field(min_length=3, max_length=300)


class RefundRequest(BaseModel):
    amount_cents: int | None = Field(default=None, ge=1)  # None = whatever is still refundable
    reason: str = Field(min_length=3, max_length=300)


class ManualAdjustmentRequest(BaseModel):
    kind: Literal["credit", "adjustment"]
    amount_cents: int = Field(ge=1, le=1_000_000_000_000)
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("reason must be at least 3 non-whitespace characters")
        return value


class AdminAccountResponse(BaseModel):
    id: int
    user_id: int | None
    organization_id: int | None
    billing_email: str | None
    provider: str | None
    plan_key: str | None
    status: str | None
    seats: int | None
    current_period_end: datetime | None


class AdjustmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    payment_id: int | None
    kind: str
    amount_cents: int
    currency: str
    reason: str
    status: str
    actor_user_id: int | None
    created_at: datetime


class BillingEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    provider: str
    provider_event_id: str
    event_type: str
    status: str
    attempts: int
    last_error: str | None
    received_at: datetime
    processed_at: datetime | None


class RevenueSummaryResponse(BaseModel):
    currency: str
    gross_cents: int
    fee_cents: int
    net_accrued_cents: int
    reversed_cents: int
    entries: int
    payouts_enabled: bool = False


# ----- marketplace commerce ------------------------------------------------------

class MarketplacePurchaseResponse(BaseModel):
    id: int
    listing_id: int
    listing_slug: str
    listing_name: str
    status: str
    amount_cents: int
    currency: str
    amount_refunded_cents: int
    created_at: datetime
    completed_at: datetime | None


class MarketplaceSubscriptionResponse(BaseModel):
    id: int
    listing_id: int
    listing_slug: str
    listing_name: str
    status: str
    interval: str
    amount_cents: int
    currency: str
    trial_end: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    canceled_at: datetime | None
    created_at: datetime


class PublisherSaleResponse(BaseModel):
    id: int
    listing_id: int
    listing_name: str
    kind: str
    gross_cents: int
    fee_cents: int
    net_cents: int
    fee_bps: int
    currency: str
    status: str
    created_at: datetime
    reversed_at: datetime | None


class PublisherListingSubscribers(BaseModel):
    listing_id: int
    listing_name: str
    active: int
    trialing: int
    past_due: int
    ended: int


class PublisherSubscriptionsResponse(BaseModel):
    by_listing: list[PublisherListingSubscribers]
    subscriptions: list[MarketplaceSubscriptionResponse]


class CommissionSummaryResponse(BaseModel):
    currency: str
    gross_cents: int
    commission_cents: int
    publisher_net_cents: int
    reversed_gross_cents: int
    entries: int
