"""Administrator billing controls. Every mutation is attributed to the
acting admin and written to the audit log (action prefix ``billing.``),
which doubles as the billing audit history."""
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.factory import get_provider
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.billing.models import (
    Adjustment, BillingAccount, BillingEvent, Payment, Plan, PublisherRevenueEntry, Subscription,
)
from app.domain.marketplace.models import Publisher
from app.repositories.billing_repository import BillingRepository
from app.services.audit_service import AuditService
from app.services.billing_service import BillingOwner, BillingService, snapshot_of
from app.services.billing_state_service import BillingStateService
from app.services.billing_webhook_service import BillingWebhookService
from app.services.entitlement_service import FEATURE_KEYS, LIMIT_KEYS


def validate_limits(limits: dict) -> dict:
    clean = {}
    for key, value in limits.items():
        if key not in LIMIT_KEYS:
            raise ValidationAppError(f"Unknown limit: {key}")
        if value is None:
            continue  # absent == inherit the platform default
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValidationAppError(f"Limit {key} must be a non-negative number (0 = unlimited)")
        clean[key] = value
    return clean


def validate_features(features: dict) -> dict:
    for key, value in features.items():
        if key not in FEATURE_KEYS:
            raise ValidationAppError(f"Unknown feature: {key}")
        if not isinstance(value, bool):
            raise ValidationAppError(f"Feature {key} must be true or false")
    return features


class BillingAdminService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = BillingRepository(session)
        self._audit = AuditService(session)

    # ----- plans ----------------------------------------------------------
    async def update_plan(self, plan_id: int, admin, changes: dict, request: Request | None = None) -> Plan:
        plan = await self._session.get(Plan, plan_id, with_for_update=True)
        if plan is None:
            raise NotFoundError("Plan not found")
        before = {}
        if "limits" in changes and changes["limits"] is not None:
            changes["limits"] = validate_limits(changes["limits"])
        if "features" in changes and changes["features"] is not None:
            changes["features"] = validate_features(changes["features"])
        if changes.get("provider_price_ids") is not None:
            ids = changes["provider_price_ids"]
            if set(ids) - {"month", "year"} or not all(isinstance(v, str) and 3 <= len(v) <= 80 for v in ids.values()):
                raise ValidationAppError("provider_price_ids must map month/year to price id strings")
        if plan.key == "free" and (changes.get("is_active") is False or changes.get("self_serve")):
            raise ValidationAppError("The Free plan must stay active and cannot be sold")
        if plan.key == "free" and any(changes.get(k) for k in ("price_cents_month", "price_cents_year")):
            raise ValidationAppError("The Free plan has no price")
        for key, value in changes.items():
            if value is None:
                continue
            before[key] = getattr(plan, key)
            setattr(plan, key, value)
        if plan.max_seats is not None and plan.max_seats < plan.min_seats:
            raise ValidationAppError("max_seats cannot be below min_seats")
        await self._session.flush()
        await self._audit.record("billing.plan_updated", actor_user_id=admin.id, resource_type="billing_plan",
                                 resource_id=plan.id, details={"plan": plan.key, "before": before,
                                                               "after": {k: getattr(plan, k) for k in before}}, request=request)
        return plan

    # ----- accounts / subscriptions --------------------------------------
    async def list_accounts(self, before_id: int | None, limit: int) -> list[dict]:
        stmt = select(BillingAccount).order_by(BillingAccount.id.desc()).limit(limit)
        if before_id:
            stmt = stmt.where(BillingAccount.id < before_id)
        out = []
        for account in (await self._session.execute(stmt)).scalars().all():
            sub = await self._repo.live_subscription(account.id) or await self._repo.latest_subscription(account.id)
            plan = await self._repo.plan_by_id(sub.plan_id) if sub else None
            out.append({"id": account.id, "user_id": account.user_id, "organization_id": account.organization_id,
                        "billing_email": account.billing_email, "provider": account.provider,
                        "plan_key": plan.key if plan else None, "status": sub.status if sub else None,
                        "seats": sub.seats if sub else None,
                        "current_period_end": sub.current_period_end if sub else None})
        return out

    async def grant_subscription(self, admin, *, user_id: int | None, organization_id: int | None, plan_key: str,
                                 interval: str, seats: int | None, period_end: datetime | None, reason: str,
                                 request: Request | None = None) -> Subscription:
        """Admin-assigned plan (Enterprise contracts, comps). Provider 'manual':
        invoiced/handled offline, entitlement ends at ``period_end`` if given."""
        if (user_id is None) == (organization_id is None):
            raise ValidationAppError("Provide exactly one of user_id or organization_id")
        owner = BillingOwner(user_id=user_id, org_id=organization_id)
        plan = await self._repo.plan_by_key(plan_key)
        if plan is None or not plan.is_active:
            raise NotFoundError("Plan not found")
        if plan.key == "free":
            raise ValidationAppError("Free is the default; cancel the subscription instead")
        if plan.scope != owner.scope:
            raise ValidationAppError(f"This plan is for {plan.scope} accounts")
        if period_end is not None and period_end <= datetime.now(timezone.utc):
            raise ValidationAppError("period_end must be in the future")
        if owner.is_org:
            from app.domain.organizations.models import Organization
            if await self._session.get(Organization, organization_id) is None:
                raise NotFoundError("Organization not found")
        else:
            from app.domain.users.models import User
            if await self._session.get(User, user_id) is None:
                raise NotFoundError("User not found")
        service = BillingService(self._session, self._settings)
        account = await service.account_for(owner, create=True)
        account = await self._repo.account_by_id(account.id, for_update=True)
        if await self._repo.live_subscription(account.id) is not None:
            raise ConflictError("The account already has a live subscription; cancel it first")
        count = (seats or plan.min_seats) if owner.is_org else 1
        sub = Subscription(account_id=account.id, plan_id=plan.id, status="active", interval=interval, seats=count,
                           provider="manual", current_period_start=datetime.now(timezone.utc),
                           current_period_end=period_end, created_by=admin.id)
        self._session.add(sub)
        await self._session.flush()
        await self._audit.record("billing.subscription_granted", actor_user_id=admin.id, organization_id=organization_id,
                                 resource_type="subscription", resource_id=sub.id,
                                 details={"plan": plan.key, "seats": count, "reason": reason,
                                          "period_end": period_end.isoformat() if period_end else None}, request=request)
        return sub

    async def cancel_subscription(self, admin, account_id: int, immediately: bool, reason: str,
                                  request: Request | None = None) -> Subscription:
        account = await self._repo.account_by_id(account_id)
        if account is None:
            raise NotFoundError("Billing account not found")
        sub = await self._repo.live_subscription(account.id, for_update=True)
        if sub is None:
            raise NotFoundError("No live subscription")
        if sub.provider == "manual":
            sub.status, sub.canceled_at, sub.cancel_at_period_end = "canceled", datetime.now(timezone.utc), False
            await self._session.flush()
        else:
            owner = BillingOwner(user_id=account.user_id, org_id=account.organization_id)
            sub = await BillingService(self._session, self._settings).cancel(owner, admin, immediately=immediately, request=request)
        await self._audit.record("billing.admin_canceled", actor_user_id=admin.id, organization_id=account.organization_id,
                                 resource_type="subscription", resource_id=sub.id,
                                 details={"immediately": immediately, "reason": reason}, request=request)
        return sub

    async def reconcile(self, admin, account_id: int, request: Request | None = None) -> Subscription | None:
        """Re-read the subscription from the provider and apply it (repairs a missed webhook)."""
        account = await self._repo.account_by_id(account_id)
        if account is None:
            raise NotFoundError("Billing account not found")
        sub = await self._repo.live_subscription(account.id, for_update=True)
        if sub is None or sub.provider == "manual":
            return sub
        provider = get_provider(self._settings)
        plan = await self._repo.plan_by_id(sub.plan_id)
        local = snapshot_of(sub, account, (plan.provider_price_ids or {}).get(sub.interval))
        snap = await provider.retrieve_subscription(subscription_id=sub.provider_subscription_id, local=local)
        sub = await BillingStateService(self._session, self._settings).apply_subscription(
            account, snap, provider.name, event_at=None, deleted=snap.status == "canceled", actor_id=admin.id)
        await self._audit.record("billing.reconciled", actor_user_id=admin.id, organization_id=account.organization_id,
                                 resource_type="subscription", resource_id=sub.id, details={"status": sub.status}, request=request)
        return sub

    # ----- refunds --------------------------------------------------------
    async def refund(self, admin, payment_id: int, amount_cents: int | None, reason: str, idempotency_key: str,
                     request: Request | None = None) -> Adjustment:
        existing = (await self._session.execute(
            select(Adjustment).where(Adjustment.idempotency_key == idempotency_key))).scalar_one_or_none()
        if existing is not None:
            return existing  # a retried request returns the original outcome
        payment = await self._session.get(Payment, payment_id, with_for_update=True)
        if payment is None or payment.status not in ("succeeded", "partially_refunded"):
            raise ValidationAppError("Only a succeeded payment can be refunded")
        refundable = payment.amount_cents - await self._repo.refunded_total(payment.id)
        amount = refundable if amount_cents is None else amount_cents
        if amount <= 0 or amount > refundable:
            raise ValidationAppError(f"Refund must be between 1 and {refundable} cents")
        adjustment = Adjustment(account_id=payment.account_id, payment_id=payment.id, invoice_id=payment.invoice_id,
                                kind="refund", amount_cents=amount, currency=payment.currency, reason=reason,
                                status="pending", idempotency_key=idempotency_key, actor_user_id=admin.id)
        self._session.add(adjustment)
        await self._session.flush()
        await self._session.commit()  # the pending row is durable BEFORE money moves
        provider = get_provider(self._settings)
        try:
            refund_id = await provider.refund_payment(payment_id=payment.provider_payment_id, amount_cents=amount,
                                                      reason=reason, idempotency_key=f"refund:{idempotency_key}")
        except Exception:
            adjustment = await self._session.get(Adjustment, adjustment.id)
            adjustment.status = "failed"
            await self._audit.record("billing.refund_failed", actor_user_id=admin.id, outcome="failure",
                                     resource_type="billing_payment", resource_id=payment_id,
                                     details={"amount_cents": amount}, request=request)
            await self._session.commit()
            raise
        adjustment = await self._session.get(Adjustment, adjustment.id)
        adjustment.status, adjustment.provider_refund_id = "completed", refund_id
        await BillingStateService(self._session, self._settings).apply_refund(
            payment.provider, payment.provider_payment_id, await self._repo.refunded_total(payment.id))
        account = await self._repo.account_by_id(payment.account_id)
        await self._audit.record("billing.refund_issued", actor_user_id=admin.id, organization_id=account.organization_id,
                                 resource_type="billing_payment", resource_id=payment_id,
                                 details={"amount_cents": amount, "reason": reason}, request=request)
        return adjustment

    # ----- manual credits / adjustments ----------------------------------
    async def record_adjustment(self, admin, account_id: int, kind: str, amount_cents: int, reason: str,
                                idempotency_key: str, request: Request | None = None) -> Adjustment:
        """Record a completed manual credit/adjustment ledger entry.

        No provider call and no money move: this is an attributed accounting
        entry (audit-logged) that does not alter subscription entitlements.
        The unique idempotency key makes a retried submission a no-op; reusing
        the same key with different parameters is refused.
        """
        if kind not in ("credit", "adjustment"):
            raise ValidationAppError("kind must be credit or adjustment")
        if amount_cents <= 0:
            raise ValidationAppError("amount_cents must be positive")
        reason = reason.strip()
        if len(reason) < 3:
            raise ValidationAppError("reason must be at least 3 characters")
        # Locking the account serialises concurrent submissions for one account,
        # so a duplicate idempotency key cannot race past the existence check.
        account = await self._repo.account_by_id(account_id, for_update=True)
        if account is None:
            raise NotFoundError("Billing account not found")
        existing = (await self._session.execute(
            select(Adjustment).where(Adjustment.idempotency_key == idempotency_key))).scalar_one_or_none()
        if existing is not None:
            if (existing.account_id != account.id or existing.kind != kind
                    or existing.amount_cents != amount_cents or existing.reason != reason):
                raise ConflictError("Idempotency-Key was already used with different parameters")
            return existing
        currency = await self._account_currency(account)
        adjustment = Adjustment(
            account_id=account.id, payment_id=None, invoice_id=None, kind=kind, amount_cents=amount_cents,
            currency=currency, reason=reason, status="completed", idempotency_key=idempotency_key,
            actor_user_id=admin.id,
        )
        self._session.add(adjustment)
        await self._session.flush()
        await self._audit.record(
            "billing.credit_recorded" if kind == "credit" else "billing.adjustment_recorded",
            actor_user_id=admin.id, organization_id=account.organization_id,
            resource_type="billing_adjustment", resource_id=adjustment.id,
            details={"kind": kind, "amount_cents": amount_cents, "currency": currency, "reason": reason},
            request=request,
        )
        return adjustment

    async def _account_currency(self, account: BillingAccount) -> str:
        sub = await self._repo.live_subscription(account.id) or await self._repo.latest_subscription(account.id)
        if sub is not None:
            plan = await self._repo.plan_by_id(sub.plan_id)
            if plan is not None:
                return plan.currency
        payments = await self._repo.payments(account.id, None, 1)
        return payments[0].currency if payments else "USD"

    # ----- webhook events -------------------------------------------------
    async def list_events(self, status: str | None, before_id: int | None, limit: int) -> list[BillingEvent]:
        stmt = select(BillingEvent).order_by(BillingEvent.id.desc()).limit(limit)
        if status:
            stmt = stmt.where(BillingEvent.status == status)
        if before_id:
            stmt = stmt.where(BillingEvent.id < before_id)
        return list((await self._session.execute(stmt)).scalars().all())

    async def requeue_event(self, admin, event_id: int, request: Request | None = None) -> BillingEvent:
        event = await BillingWebhookService(self._session, self._settings).requeue(event_id)
        if event is None:
            raise NotFoundError("Event not found")
        await self._audit.record("billing.event_requeued", actor_user_id=admin.id, resource_type="billing_event",
                                 resource_id=event_id, request=request)
        return event

    # ----- publisher revenue (attribution only) --------------------------
    async def revenue_summary(self, publisher_id: int) -> dict:
        rows = (await self._session.execute(
            select(PublisherRevenueEntry.status, PublisherRevenueEntry.currency,
                   func.coalesce(func.sum(PublisherRevenueEntry.gross_cents), 0),
                   func.coalesce(func.sum(PublisherRevenueEntry.fee_cents), 0),
                   func.coalesce(func.sum(PublisherRevenueEntry.net_cents), 0), func.count(PublisherRevenueEntry.id))
            .where(PublisherRevenueEntry.publisher_id == publisher_id)
            .group_by(PublisherRevenueEntry.status, PublisherRevenueEntry.currency)
        )).all()
        summary: dict = {}
        for status, currency, gross, fee, net, count in rows:
            item = summary.setdefault(currency, {"currency": currency, "gross_cents": 0, "fee_cents": 0,
                                                 "net_accrued_cents": 0, "reversed_cents": 0, "entries": 0,
                                                 "payouts_enabled": False})
            if status == "accrued":
                item["gross_cents"] += int(gross)
                item["fee_cents"] += int(fee)
                item["net_accrued_cents"] += int(net)
            else:
                item["reversed_cents"] += int(net)
            item["entries"] += int(count)
        return summary

