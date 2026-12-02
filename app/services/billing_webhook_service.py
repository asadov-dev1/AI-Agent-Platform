"""Webhook pipeline: verify -> persist (idempotent) -> process -> retry.

1. The signature is verified over the RAW body before anything is parsed
   or stored; an unauthentic delivery changes nothing.
2. The event is stored in ``billing_events`` under UNIQUE (provider,
   event id): a redelivery finds the row and is not processed twice.
3. Processing runs in a savepoint. Failure marks the row ``failed`` with
   exponential backoff (``next_retry_at``) and the retry sweep
   (``process_due``) re-runs it, up to BILLING_WEBHOOK_MAX_ATTEMPTS, then
   it is parked as ``dead`` for an administrator. Data that contradicts
   our records (BillingDataError) is parked immediately -- retrying cannot
   fix it.
4. Once the event is durably stored the delivery is acknowledged: retries
   are ours, so a processing bug never depends on the provider's schedule.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.base import (
    NormalizedEvent, PaymentProvider, WebhookPayloadError, WebhookSignatureError,
)
from app.billing.factory import provider_for
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, ValidationAppError
from app.core.logging import get_logger
from app.domain.billing.models import BillingEvent
from app.repositories.billing_repository import BillingRepository
from app.services.audit_service import AuditService
from app.services.billing_state_service import BillingDataError, BillingStateService

logger = get_logger(__name__)


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * 2 ** max(attempts - 1, 0), 3600))


class BillingWebhookService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = BillingRepository(session)
        self._state = BillingStateService(session, self._settings)
        self._audit = AuditService(session)

    async def receive(self, provider_name: str, body: bytes, signature: str | None) -> str:
        """Returns the outcome: processed | duplicate | ignored | failed | dead."""
        provider = provider_for(self._settings, provider_name)
        try:
            raw = provider.verify_webhook(body, signature)
        except WebhookSignatureError:
            logger.warning("billing_webhook_bad_signature", extra={"provider": provider_name})
            raise AuthenticationError("Invalid webhook signature") from None
        except WebhookPayloadError:
            raise ValidationAppError("Unparsable webhook payload") from None

        event = await self._repo.insert_event(
            provider=provider_name, provider_event_id=raw.id, event_type=raw.type,
            occurred_at=raw.created, payload=raw.payload,
        )
        if event is None:
            existing = await self._repo.event_by_provider_id(provider_name, raw.id)
            if existing is None or existing.status in ("processed", "ignored", "dead"):
                return "duplicate"
            event = existing  # stored but not yet processed: process it now
        await self._session.commit()
        return await self.process(event.id, provider)

    async def process(self, event_id: int, provider: PaymentProvider) -> str:
        from sqlalchemy import select

        event = (await self._session.execute(
            select(BillingEvent).where(BillingEvent.id == event_id).with_for_update(skip_locked=True)
        )).scalar_one_or_none()
        if event is None or event.status in ("processed", "ignored", "dead"):
            return "duplicate"  # processed, parked, or being handled by another worker
        from app.billing.stripe_wire import parse_raw_event
        import json

        raw = parse_raw_event(json.dumps(event.payload).encode())
        normalized = provider.normalize(raw)
        event.attempts += 1
        try:
            async with self._session.begin_nested():
                handled = 0
                for item in normalized:
                    handled += await self._dispatch(provider.name, item, event)
            event.status = "processed" if handled else "ignored"
            event.last_error = None
            event.next_retry_at = None
            event.processed_at = datetime.now(timezone.utc)
        except BillingDataError as exc:
            event.status = "dead"
            event.last_error = str(exc)[:500]
            await self._audit.record("billing.webhook_rejected", outcome="failure", resource_type="billing_event",
                                     resource_id=event.id, details={"type": event.event_type, "reason": str(exc)[:200]})
        except Exception as exc:  # noqa: BLE001 - recorded, retried, never crashes the delivery
            event.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            if event.attempts >= self._settings.billing_webhook_max_attempts:
                event.status = "dead"
                await self._audit.record("billing.webhook_dead", outcome="failure", resource_type="billing_event",
                                         resource_id=event.id, details={"type": event.event_type})
            else:
                event.status = "failed"
                event.next_retry_at = datetime.now(timezone.utc) + _backoff(event.attempts)
            logger.warning("billing_webhook_processing_failed",
                           extra={"event_id": event.id, "type": event.event_type, "attempts": event.attempts})
        await self._session.commit()
        return event.status

    async def process_due(self, limit: int = 50) -> int:
        """Retry sweep (Celery beat). Returns how many events were attempted."""
        count = 0
        for event in await self._repo.claim_retryable_events(datetime.now(timezone.utc), limit):
            provider = provider_for(self._settings, event.provider)
            await self._session.commit()  # release the claim lock; process() re-locks
            await self.process(event.id, provider)
            count += 1
        return count

    async def requeue(self, event_id: int) -> BillingEvent | None:
        """Admin: give a dead/failed event another full set of attempts."""
        event = await self._session.get(BillingEvent, event_id, with_for_update=True)
        if event is None:
            return None
        event.status, event.attempts, event.next_retry_at = "failed", 0, None
        await self._session.flush()
        return event

    # ----- dispatch -------------------------------------------------------
    async def _account(self, provider: str, customer_id: str | None):
        if not customer_id:
            raise BillingDataError("event has no customer")
        account = await self._repo.account_by_customer(provider, customer_id)
        if account is None:
            raise BillingDataError("unknown customer")  # not ours: never create state from it
        return account

    async def _dispatch(self, provider: str, item: NormalizedEvent, event: BillingEvent) -> int:
        d = item.data
        if item.kind == "checkout.completed":
            checkout = await self._repo.checkout_by_session(provider, str(d["session_id"]), for_update=True)
            if checkout is None:
                raise BillingDataError("checkout session was not created by this platform")
            account = await self._account(provider, d.get("customer_id"))
            if checkout.account_id != account.id:
                raise BillingDataError("checkout belongs to a different customer")
            if checkout.status != "completed":
                # listing_subscription: state comes from the subscription events themselves.
                if checkout.kind == "purchase":
                    await self._state.complete_purchase(checkout, provider, d)
                checkout.status = "completed"
                checkout.completed_at = datetime.now(timezone.utc)
            return 1
        if item.kind in ("subscription.updated", "subscription.deleted"):
            snap = item.subscription
            account = await self._account(provider, snap.customer_id)
            if await self._state.marketplace_subscription_for(provider, snap) is not None:
                await self._state.apply_marketplace_subscription(
                    account, snap, provider, event_at=event.occurred_at, deleted=item.kind == "subscription.deleted")
                return 1
            await self._state.apply_subscription(account, snap, provider, event_at=event.occurred_at,
                                                 deleted=item.kind == "subscription.deleted")
            return 1
        if item.kind == "invoice.upsert":
            invoice = await self._state.upsert_invoice(await self._account(provider, d["customer_id"]), provider, d)
            await self._state.accrue_subscription_invoice(invoice, provider, d)
            return 1
        if item.kind in ("payment.succeeded", "payment.failed"):
            if not d.get("customer_id"):
                return 0
            account = await self._account(provider, d["customer_id"])
            await self._state.upsert_payment(
                account, provider, d, status="succeeded" if item.kind == "payment.succeeded" else "failed")
            return 1
        if item.kind == "refund.updated":
            if d.get("payment_id") is None:
                return 0
            return 1 if await self._state.apply_refund(provider, d["payment_id"], d["amount_refunded_cents"]) else 0
        return 0
