"""Payment-provider abstraction.

Services depend on ``PaymentProvider`` only. A provider turns provider
specifics (REST calls, webhook wire format) into the normalized shapes
below; everything after that -- idempotency, ordering, reconciliation,
entitlement -- is provider-neutral and lives in the billing services.

Providers never decide whether a payment happened on the strength of
client input: ``verify_webhook`` authenticates a delivery by signature,
and ``normalize`` is the only producer of events the services act on.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from app.core.exceptions import PaymentsUnavailableError, ProviderError


class PaymentProviderError(ProviderError):
    error_code = "payment_provider_error"


class WebhookSignatureError(Exception):
    """The delivery is not authentic (bad/missing/expired signature)."""


class WebhookPayloadError(Exception):
    """The delivery is authentic but not a parsable event."""


@dataclass(frozen=True)
class RawEvent:
    id: str
    type: str
    created: datetime
    object: dict
    payload: dict  # full event, stored (already free of card data -- providers never send it)


@dataclass(frozen=True)
class SubscriptionSnapshot:
    subscription_id: str
    customer_id: str
    status: str            # provider status, mapped to ours by the service
    price_id: str | None
    quantity: int
    interval: str | None   # month | year
    period_start: datetime | None
    period_end: datetime | None
    cancel_at_period_end: bool = False
    canceled_at: datetime | None = None
    trial_end: datetime | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedEvent:
    """kind: checkout.completed | subscription.updated | subscription.deleted
    | invoice.upsert | payment.succeeded | payment.failed | refund.updated"""
    kind: str
    data: dict
    subscription: SubscriptionSnapshot | None = None


@dataclass(frozen=True)
class CheckoutSession:
    id: str
    url: str


class PaymentProvider(ABC):
    name: str

    # ----- outbound ------------------------------------------------------
    @abstractmethod
    async def create_customer(self, *, email: str | None, metadata: dict, idempotency_key: str) -> str: ...

    @abstractmethod
    async def create_subscription_checkout(
        self, *, customer_id: str, price_id: str, quantity: int, trial_days: int,
        metadata: dict, success_url: str, cancel_url: str, idempotency_key: str,
    ) -> CheckoutSession: ...

    @abstractmethod
    async def create_payment_checkout(
        self, *, customer_id: str, name: str, amount_cents: int, currency: str,
        metadata: dict, success_url: str, cancel_url: str, idempotency_key: str,
    ) -> CheckoutSession: ...

    @abstractmethod
    async def create_recurring_checkout(
        self, *, customer_id: str, name: str, amount_cents: int, currency: str, interval: str,
        trial_days: int, metadata: dict, success_url: str, cancel_url: str, idempotency_key: str,
    ) -> CheckoutSession:
        """A subscription checkout priced inline (marketplace listings have
        publisher-set prices, not pre-created provider prices)."""

    @abstractmethod
    async def create_portal_session(self, *, customer_id: str, return_url: str) -> str: ...

    @abstractmethod
    async def update_subscription(
        self, *, subscription_id: str, price_id: str, quantity: int, prorate: bool,
        idempotency_key: str, local: SubscriptionSnapshot,
    ) -> SubscriptionSnapshot: ...

    @abstractmethod
    async def set_cancel_at_period_end(
        self, *, subscription_id: str, cancel: bool, idempotency_key: str, local: SubscriptionSnapshot,
    ) -> SubscriptionSnapshot: ...

    @abstractmethod
    async def cancel_subscription_now(
        self, *, subscription_id: str, idempotency_key: str, local: SubscriptionSnapshot,
    ) -> SubscriptionSnapshot: ...

    @abstractmethod
    async def retrieve_subscription(self, *, subscription_id: str, local: SubscriptionSnapshot) -> SubscriptionSnapshot: ...

    @abstractmethod
    async def refund_payment(
        self, *, payment_id: str, amount_cents: int, reason: str, idempotency_key: str,
    ) -> str: ...

    # ----- inbound -------------------------------------------------------
    @abstractmethod
    def verify_webhook(self, payload: bytes, signature_header: str | None) -> RawEvent: ...

    @abstractmethod
    def normalize(self, event: RawEvent) -> list[NormalizedEvent]: ...
