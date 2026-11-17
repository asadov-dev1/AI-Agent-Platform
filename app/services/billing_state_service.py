"""The ONE place provider facts become local billing state.

Both the webhook pipeline and server-side lifecycle actions (change plan,
cancel, reconcile) feed provider snapshots through here, so a state
transition has exactly one implementation. Rules:

* Ordering: an event older than the newest one applied is ignored
  (``last_event_at``), so out-of-order delivery cannot roll state back.
* Idempotency: every upsert is keyed by the provider's own id; applying
  the same fact twice changes nothing.
* The provider is the authority for payment facts; the client is never.
* One live subscription per account (DB-enforced); a second one is
  reported, never silently merged.
"""
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.base import SubscriptionSnapshot
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.domain.billing.models import (
    Adjustment, BillingAccount, Checkout, Invoice, MarketplacePurchase, Payment, Plan,
    PublisherRevenueEntry, Subscription,
)
from app.domain.marketplace.models import Listing
from app.repositories.billing_repository import BillingRepository
from app.services.audit_service import AuditService

logger = get_logger(__name__)

_STATUS_MAP = {
    "active": "active", "trialing": "trialing", "past_due": "past_due", "canceled": "canceled",
    "unpaid": "unpaid", "incomplete": "incomplete", "incomplete_expired": "expired", "paused": "unpaid",
}
_INVOICE_RANK = {"draft": 0, "open": 1, "uncollectible": 2, "void": 3, "paid": 3}


class BillingDataError(Exception):
    """A verified event whose content contradicts our records. Not retried:
    retrying cannot fix it, so it is parked ('dead') and surfaced to admins."""


class BillingStateService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = BillingRepository(session)
        self._audit = AuditService(session)

    async def _notify_billing_owner(self, account: BillingAccount, kind: str, title: str, body: str) -> None:
        """Dunning notice to whoever pays: the org's billing owner, else the
        personal account's user. Goes through NotificationService, so the
        user's channel preferences (push/email, quiet hours) apply."""
        user_id = account.billing_owner_user_id or account.user_id
        if user_id is None:
            return
        from app.services.notification_service import NotificationService

        await NotificationService(self._session).notify(
            user_id, kind=kind, title=title, body=body, resource_type="billing_account", resource_id=account.id,
        )

    # ----- subscriptions --------------------------------------------------
    async def _resolve_plan(self, snap: SubscriptionSnapshot) -> tuple[Plan | None, str | None]:
        if snap.price_id:
            found = await self._repo.plan_by_price_id(snap.price_id)
            if found:
                return found
        key = snap.metadata.get("plan_key")
        if key:
            plan = await self._repo.plan_by_key(str(key))
            if plan is not None:
                return plan, snap.interval or snap.metadata.get("interval")
        return None, None

    async def apply_subscription(
        self, account: BillingAccount, snap: SubscriptionSnapshot, provider: str, *,
        event_at: datetime | None, deleted: bool = False, actor_id: int | None = None,
    ) -> Subscription | None:
        meta_account = snap.metadata.get("account_id")
        if meta_account is not None and str(meta_account) != str(account.id):
            raise BillingDataError("subscription metadata does not match the customer's account")

        now = datetime.now(timezone.utc)
        sub = await self._repo.subscription_by_provider_id(provider, snap.subscription_id, for_update=True)
        if sub is not None and sub.last_event_at and event_at and event_at < sub.last_event_at:
            return sub  # stale delivery
        status = "canceled" if deleted else _STATUS_MAP.get(snap.status, "incomplete")
        plan, interval = await self._resolve_plan(snap)

        if sub is None:
            if plan is None:
                raise BillingDataError("subscription price does not map to a known plan")
            other = await self._repo.live_subscription(account.id)
            if other is not None and status in ("incomplete", "trialing", "active", "past_due", "unpaid"):
                await self._audit.record(
                    "billing.duplicate_subscription", organization_id=account.organization_id,
                    outcome="failure", resource_type="billing_account", resource_id=account.id,
                    details={"existing": other.provider_subscription_id, "incoming": snap.subscription_id},
                )
                raise BillingDataError("account already has a live subscription")
            sub = Subscription(
                account_id=account.id, plan_id=plan.id, status=status, interval=interval or "month",
                seats=max(1, snap.quantity) if account.organization_id else 1, provider=provider,
                provider_subscription_id=snap.subscription_id, created_by=actor_id,
            )
            self._session.add(sub)
        else:
            # A scheduled downgrade is already set at the provider (so the next
            # invoice is right) while the local plan stays until the period ends.
            period_advanced = bool(snap.period_start and sub.current_period_start
                                   and snap.period_start > sub.current_period_start)
            if plan is not None and sub.pending_plan_id and plan.id == sub.pending_plan_id and not period_advanced:
                pass
            elif plan is not None:
                sub.plan_id = plan.id
                if interval:
                    sub.interval = interval
                if account.organization_id:
                    sub.seats = max(1, snap.quantity)
                if sub.pending_plan_id == plan.id:
                    sub.pending_plan_id = sub.pending_interval = sub.pending_seats = None
            sub.status = status

        if status == "past_due":
            if sub.past_due_since is None:  # the transition only, never on replays
                await self._notify_billing_owner(
                    account, "billing.past_due", "Your subscription payment is overdue",
                    f"Update your payment method within {self._settings.billing_past_due_grace_days} days "
                    "to keep your plan's features.",
                )
            sub.past_due_since = sub.past_due_since or now
        elif status in ("active", "trialing"):
            sub.past_due_since = None
        sub.current_period_start = snap.period_start or sub.current_period_start
        sub.current_period_end = snap.period_end or sub.current_period_end
        sub.trial_end = snap.trial_end
        sub.cancel_at_period_end = snap.cancel_at_period_end
        sub.canceled_at = snap.canceled_at or (now if status == "canceled" and sub.canceled_at is None else sub.canceled_at)
        sub.last_event_at = event_at or now
        await self._session.flush()
        return sub

    async def apply_due_pending_changes(self, now: datetime | None = None) -> int:
        """Safety net: a scheduled downgrade whose period has ended is applied
        locally even if the renewal webhook was missed."""
        now = now or datetime.now(timezone.utc)
        count = 0
        for sub in await self._repo.due_pending_changes(now):
            sub.plan_id = sub.pending_plan_id
            if sub.pending_interval:
                sub.interval = sub.pending_interval
            if sub.pending_seats:
                sub.seats = sub.pending_seats
            sub.pending_plan_id = sub.pending_interval = sub.pending_seats = None
            await self._audit.record("billing.downgrade_applied", resource_type="subscription", resource_id=sub.id)
            count += 1
        await self._session.flush()
        return count

    # ----- invoices / payments -------------------------------------------
    async def upsert_invoice(self, account: BillingAccount, provider: str, data: dict) -> Invoice:
        invoice = await self._repo.invoice_by_provider_id(provider, data["invoice_id"])
        sub = None
        if data.get("subscription_id"):
            sub = await self._repo.subscription_by_provider_id(provider, data["subscription_id"])
        fields = dict(
            number=data.get("number"), currency=data["currency"], subtotal_cents=data["subtotal_cents"],
            tax_cents=data["tax_cents"], total_cents=data["total_cents"], amount_paid_cents=data["amount_paid_cents"],
            period_start=data.get("period_start"), period_end=data.get("period_end"), lines=data.get("lines") or [],
            hosted_invoice_url=data.get("hosted_invoice_url"), pdf_url=data.get("pdf_url"),
            issued_at=data.get("issued_at"), paid_at=data.get("paid_at"),
        )
        status = data["status"] if data["status"] in _INVOICE_RANK else "open"
        if invoice is None:
            invoice = Invoice(account_id=account.id, provider=provider, provider_invoice_id=data["invoice_id"],
                              status=status, subscription_id=sub.id if sub else None, **fields)
            self._session.add(invoice)
        else:
            if invoice.account_id != account.id:
                raise BillingDataError("invoice belongs to a different account")
            if _INVOICE_RANK[status] >= _INVOICE_RANK[invoice.status]:  # never regress paid -> open
                invoice.status = status
                for k, v in fields.items():
                    setattr(invoice, k, v)
            if sub and invoice.subscription_id is None:
                invoice.subscription_id = sub.id
        await self._session.flush()
        return invoice

    async def upsert_payment(self, account: BillingAccount, provider: str, data: dict, *, status: str) -> Payment:
        payment = await self._repo.payment_by_provider_id(provider, data["payment_id"], for_update=True)
        invoice = None
        if data.get("invoice_id"):
            invoice = await self._repo.invoice_by_provider_id(provider, data["invoice_id"])
        previous_status = payment.status if payment is not None else None
        if payment is None:
            payment = Payment(
                account_id=account.id, provider=provider, provider_payment_id=data["payment_id"],
                amount_cents=data["amount_cents"], currency=data["currency"], status=status,
                failure_code=data.get("failure_code"), invoice_id=invoice.id if invoice else None,
            )
            self._session.add(payment)
        else:
            if payment.account_id != account.id:
                raise BillingDataError("payment belongs to a different account")
            # succeeded wins over a late 'failed' retry notification; refunds are never undone here
            if payment.status in ("pending", "failed"):
                payment.status = status
                payment.failure_code = data.get("failure_code") if status == "failed" else None
            if invoice and payment.invoice_id is None:
                payment.invoice_id = invoice.id
        await self._session.flush()
        if status == "failed" and payment.status == "failed" and previous_status != "failed":
            await self._notify_billing_owner(
                account, "billing.payment_failed", "A payment failed",
                f"A payment of {payment.amount_cents / 100:.2f} {payment.currency.upper()} could not be "
                "collected. Check your payment method in Billing.",
            )
        return payment

    async def apply_refund(self, provider: str, payment_id: str, refunded_cents: int) -> Payment | None:
        payment = await self._repo.payment_by_provider_id(provider, payment_id, for_update=True)
        if payment is None:
            return None
        refunded = min(max(payment.amount_refunded_cents, refunded_cents), payment.amount_cents)  # idempotent: monotonic
        payment.amount_refunded_cents = refunded
        if refunded >= payment.amount_cents:
            payment.status = "refunded"
        elif refunded > 0:
            payment.status = "partially_refunded"
        if payment.invoice_id:
            invoice = await self._session.get(Invoice, payment.invoice_id)
            if invoice is not None:
                invoice.amount_refunded_cents = max(invoice.amount_refunded_cents, refunded)
        await self._session.flush()
        if payment.status == "refunded":
            await self._reverse_purchase_for_payment(payment)
        return payment

    # ----- marketplace purchases -----------------------------------------
    async def complete_purchase(self, checkout: Checkout, provider: str, data: dict) -> MarketplacePurchase:
        from sqlalchemy import select

        purchase = (await self._session.execute(
            select(MarketplacePurchase).where(MarketplacePurchase.checkout_id == checkout.id).with_for_update()
        )).scalar_one_or_none()
        if purchase is None:
            raise BillingDataError("checkout has no purchase")
        if purchase.status == "completed":
            return purchase
        # Never trust the amount a confirmation claims: it must equal the price we snapshotted.
        if int(data.get("amount_total") or -1) != purchase.amount_cents or \
                str(data.get("currency") or "").upper() != purchase.currency:
            raise BillingDataError("paid amount does not match the purchase price")
        if data.get("payment_status") not in (None, "paid"):
            raise BillingDataError("checkout not paid")
        account = await self._repo.account_by_id(checkout.account_id)
        payment = await self.upsert_payment(account, provider, {
            "payment_id": data["payment_id"], "amount_cents": purchase.amount_cents,
            "currency": purchase.currency}, status="succeeded")
        purchase.status = "completed"
        purchase.payment_id = payment.id
        purchase.completed_at = datetime.now(timezone.utc)
        listing = await self._session.get(Listing, purchase.listing_id)
        fee = purchase.amount_cents * self._settings.marketplace_platform_fee_bps // 10_000
        self._session.add(PublisherRevenueEntry(
            publisher_id=listing.publisher_id, listing_id=listing.id, purchase_id=purchase.id,
            gross_cents=purchase.amount_cents, fee_cents=fee, net_cents=purchase.amount_cents - fee,
            currency=purchase.currency, fee_bps=self._settings.marketplace_platform_fee_bps, status="accrued",
        ))
        await self._audit.record("marketplace.purchase_completed", actor_user_id=purchase.user_id,
                                 resource_type="marketplace_listing", resource_id=listing.id,
                                 details={"amount_cents": purchase.amount_cents})
        await self._session.flush()
        return purchase

    async def _reverse_purchase_for_payment(self, payment: Payment) -> None:
        from sqlalchemy import select

        purchase = (await self._session.execute(
            select(MarketplacePurchase).where(MarketplacePurchase.payment_id == payment.id).with_for_update()
        )).scalar_one_or_none()
        if purchase is None or purchase.status == "refunded":
            return
        purchase.status = "refunded"
        entry = (await self._session.execute(
            select(PublisherRevenueEntry).where(PublisherRevenueEntry.purchase_id == purchase.id)
        )).scalar_one_or_none()
        if entry is not None and entry.status == "accrued":
            entry.status = "reversed"
            entry.reversed_at = datetime.now(timezone.utc)
        await self._audit.record("marketplace.purchase_refunded", actor_user_id=purchase.user_id,
                                 resource_type="marketplace_purchase", resource_id=purchase.id)
        await self._session.flush()
