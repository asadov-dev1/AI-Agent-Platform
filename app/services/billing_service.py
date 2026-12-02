"""Subscription lifecycle for individual and organization billing.

Every state change that involves money goes through the payment provider
first and is then mirrored locally from the provider's own answer
(BillingStateService); this service never stores a payment outcome it did
not get from the provider. Checkout confirmations arrive ONLY via the
verified webhook pipeline.
"""
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.base import SubscriptionSnapshot
from app.billing.factory import get_provider
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ConflictError, NotFoundError, PaymentRequiredError, PaymentsUnavailableError, ValidationAppError,
)
from app.domain.billing.models import (
    BillingAccount, Checkout, MarketplacePurchase, MarketplaceSubscription, Plan, Subscription,
)
from app.domain.marketplace.models import Listing, Publisher
from app.repositories.billing_repository import BillingRepository
from app.services.audit_service import AuditService
from app.services.billing_state_service import BillingStateService
from app.services.entitlement_service import EffectivePlan, EntitlementService

MP_LIVE_STATUSES = ("incomplete", "trialing", "active", "past_due", "unpaid")


@dataclass(frozen=True)
class BillingOwner:
    user_id: int | None = None
    org_id: int | None = None

    @property
    def is_org(self) -> bool:
        return self.org_id is not None

    @property
    def scope(self) -> str:
        return "organization" if self.is_org else "individual"


def _unit_price(plan: Plan, interval: str) -> int:
    return plan.price_cents_year if interval == "year" else plan.price_cents_month


def _monthly_cost(plan: Plan, interval: str, seats: int) -> float:
    return _unit_price(plan, interval) * seats / (12 if interval == "year" else 1)


def snapshot_of(sub: Subscription, account: BillingAccount, price_id: str | None) -> SubscriptionSnapshot:
    return SubscriptionSnapshot(
        subscription_id=sub.provider_subscription_id or "", customer_id=account.provider_customer_id or "",
        status=sub.status, price_id=price_id, quantity=sub.seats, interval=sub.interval,
        period_start=sub.current_period_start, period_end=sub.current_period_end,
        cancel_at_period_end=sub.cancel_at_period_end, canceled_at=sub.canceled_at, trial_end=sub.trial_end,
    )


class BillingService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = BillingRepository(session)
        self._state = BillingStateService(session, self._settings)
        self._entitlements = EntitlementService(session, self._settings)
        self._audit = AuditService(session)

    # ----- helpers --------------------------------------------------------
    async def account_for(self, owner: BillingOwner, *, create: bool = False, billing_owner_id: int | None = None):
        if owner.is_org:
            account = await self._repo.account_for_org(owner.org_id)
        else:
            account = await self._repo.account_for_user(owner.user_id)
        if account is None and create:
            account = await self._repo.ensure_account(
                user_id=owner.user_id, org_id=owner.org_id, billing_owner_user_id=billing_owner_id)
        return account

    def _price_id(self, plan: Plan, interval: str) -> str:
        configured = (plan.provider_price_ids or {}).get(interval)
        if configured:
            return configured
        if self._settings.billing_provider == "test":
            return f"price_test_{plan.key}_{interval}"
        raise PaymentsUnavailableError("This plan is not yet available for purchase")

    async def _plan_for_purchase(self, owner: BillingOwner, plan_key: str, interval: str, seats: int | None) -> tuple[Plan, int]:
        plan = await self._repo.plan_by_key(plan_key)
        if plan is None or not plan.is_active:
            raise NotFoundError("Plan not found")
        if not plan.self_serve:
            raise ValidationAppError("This plan is not available for self-service purchase. Contact sales.")
        if plan.scope != owner.scope:
            raise ValidationAppError(f"This plan is for {plan.scope} accounts")
        if interval not in ("month", "year"):
            raise ValidationAppError("Interval must be month or year")
        if _unit_price(plan, interval) <= 0:
            raise ValidationAppError("This plan has no price for the chosen interval")
        count = 1
        if owner.is_org:
            count = seats or plan.min_seats
            if count < plan.min_seats or (plan.max_seats and count > plan.max_seats):
                raise ValidationAppError(
                    f"Seats must be between {plan.min_seats} and {plan.max_seats or 'unlimited'} for this plan")
            if count < await self._entitlements.seats_in_use(owner.org_id):
                raise ValidationAppError("Fewer seats than current members and pending invitations")
        return plan, count

    async def _customer(self, account: BillingAccount, provider, email: str | None) -> str:
        if account.provider == provider.name and account.provider_customer_id:
            return account.provider_customer_id
        customer_id = await provider.create_customer(
            email=email or account.billing_email,
            metadata={"account_id": str(account.id)}, idempotency_key=f"cust:{account.id}:{provider.name}")
        account.provider, account.provider_customer_id = provider.name, customer_id
        if email and not account.billing_email:
            account.billing_email = email[:254]
        await self._session.flush()
        return customer_id

    # ----- overview -------------------------------------------------------
    async def overview(self, owner: BillingOwner) -> dict:
        effective: EffectivePlan = (
            await self._entitlements.for_org(owner.org_id) if owner.is_org
            else await self._entitlements.for_user(owner.user_id))
        account = await self.account_for(owner)
        sub = await self._repo.live_subscription(account.id) if account else None
        if sub is None and account:
            sub = await self._repo.latest_subscription(account.id)
        pending = await self._repo.plan_by_id(sub.pending_plan_id) if sub and sub.pending_plan_id else None
        return {"effective": effective, "subscription": sub, "account": account, "pending_plan": pending}

    # ----- checkout -------------------------------------------------------
    async def start_checkout(self, owner: BillingOwner, actor, plan_key: str, interval: str,
                             seats: int | None, request: Request | None = None) -> dict:
        provider = get_provider(self._settings)
        plan, count = await self._plan_for_purchase(owner, plan_key, interval, seats)
        price_id = self._price_id(plan, interval)
        account = await self.account_for(owner, create=True, billing_owner_id=actor.id if owner.is_org else None)
        account = await self._repo.account_by_id(account.id, for_update=True)
        live = await self._repo.live_subscription(account.id)
        if live is not None:
            raise ConflictError("A subscription already exists. Use change plan, or cancel it first.")
        customer_id = await self._customer(account, provider, getattr(actor, "email", None))
        metadata = {"account_id": str(account.id), "plan_key": plan.key, "interval": interval, "seats": str(count)}
        session = await provider.create_subscription_checkout(
            customer_id=customer_id, price_id=price_id, quantity=count, trial_days=plan.trial_days,
            metadata=metadata, success_url=self._settings.billing_success_url,
            cancel_url=self._settings.billing_cancel_url, idempotency_key=f"co:{account.id}:{uuid.uuid4().hex}")
        checkout = Checkout(account_id=account.id, kind="subscription", plan_id=plan.id, interval=interval, seats=count,
                            provider=provider.name, provider_session_id=session.id, requested_by=actor.id)
        self._session.add(checkout)
        await self._session.flush()
        await self._audit.record(
            "billing.checkout_started", actor_user_id=actor.id, organization_id=owner.org_id,
            resource_type="billing_account", resource_id=account.id,
            details={"plan": plan.key, "interval": interval, "seats": count}, request=request)
        return {"checkout_id": checkout.id, "url": session.url, "provider": provider.name}

    # ----- change / cancel / resume --------------------------------------
    async def _live(self, owner: BillingOwner) -> tuple[BillingAccount, Subscription]:
        account = await self.account_for(owner)
        sub = await self._repo.live_subscription(account.id, for_update=True) if account else None
        if sub is None:
            raise NotFoundError("No active subscription")
        if sub.provider == "manual":
            raise ConflictError("This subscription is managed by the platform team. Contact support to change it.")
        return account, sub

    async def change_plan(self, owner: BillingOwner, actor, plan_key: str, interval: str, seats: int | None,
                          request: Request | None = None) -> Subscription:
        provider = get_provider(self._settings)
        account, sub = await self._live(owner)
        if sub.status not in ("active", "trialing"):
            raise ConflictError("The subscription cannot be changed in its current state")
        target, count = await self._plan_for_purchase(owner, plan_key, interval, seats)
        current_plan = await self._repo.plan_by_id(sub.plan_id)
        if (target.id, interval, count) == (sub.plan_id, sub.interval, sub.seats):
            if sub.pending_plan_id is None:
                raise ConflictError("That is already your current plan")
        # Compare with what is actually being billed now.
        old_cost = _monthly_cost(current_plan, sub.interval, sub.seats)
        new_cost = _monthly_cost(target, interval, count)
        upgrade = new_cost > old_cost
        local = snapshot_of(sub, account, self._price_id(current_plan, sub.interval))
        snap = await provider.update_subscription(
            subscription_id=sub.provider_subscription_id, price_id=self._price_id(target, interval), quantity=count,
            prorate=upgrade, idempotency_key=f"chg:{sub.id}:{uuid.uuid4().hex}", local=local)
        if upgrade or (target.id, interval, count) == (sub.plan_id, sub.interval, sub.seats):
            # Immediate: the new plan applies now (upgrade), or a scheduled change is being undone.
            sub.pending_plan_id = sub.pending_interval = sub.pending_seats = None
            sub.plan_id, sub.interval = target.id, interval
            sub.seats = count if owner.is_org else 1
            mode = "upgrade"
        else:
            # Downgrade: provider bills the lower price from the next invoice; the
            # customer keeps what they paid for until the period ends.
            sub.pending_plan_id, sub.pending_interval = target.id, interval
            sub.pending_seats = count if owner.is_org else 1
            mode = "downgrade_scheduled"
        sub.current_period_end = snap.period_end or sub.current_period_end
        sub.last_event_at = datetime.now(timezone.utc)
        await self._session.flush()
        await self._audit.record(
            f"billing.{mode}", actor_user_id=actor.id, organization_id=owner.org_id, resource_type="subscription",
            resource_id=sub.id, details={"plan": target.key, "interval": interval, "seats": count}, request=request)
        return sub

    async def cancel(self, owner: BillingOwner, actor, *, immediately: bool, request: Request | None = None) -> Subscription:
        provider = get_provider(self._settings)
        account, sub = await self._live(owner)
        plan = await self._repo.plan_by_id(sub.plan_id)
        local = snapshot_of(sub, account, self._price_id(plan, sub.interval))
        if immediately:
            snap = await provider.cancel_subscription_now(
                subscription_id=sub.provider_subscription_id, idempotency_key=f"cx:{sub.id}", local=local)
            sub = await self._state.apply_subscription(account, replace(snap, status="canceled"), sub.provider,
                                                       event_at=None, deleted=True, actor_id=actor.id)
        else:
            snap = await provider.set_cancel_at_period_end(
                subscription_id=sub.provider_subscription_id, cancel=True,
                idempotency_key=f"cxe:{sub.id}:{uuid.uuid4().hex}", local=local)
            sub.cancel_at_period_end = True
            sub.pending_plan_id = sub.pending_interval = sub.pending_seats = None
        await self._session.flush()
        await self._audit.record(
            "billing.subscription_canceled", actor_user_id=actor.id, organization_id=owner.org_id,
            resource_type="subscription", resource_id=sub.id, details={"immediately": immediately}, request=request)
        return sub

    async def resume(self, owner: BillingOwner, actor, request: Request | None = None) -> Subscription:
        provider = get_provider(self._settings)
        account, sub = await self._live(owner)
        if not sub.cancel_at_period_end:
            raise ConflictError("The subscription is not scheduled to cancel")
        plan = await self._repo.plan_by_id(sub.plan_id)
        await provider.set_cancel_at_period_end(
            subscription_id=sub.provider_subscription_id, cancel=False, idempotency_key=f"rs:{sub.id}:{uuid.uuid4().hex}",
            local=snapshot_of(sub, account, self._price_id(plan, sub.interval)))
        sub.cancel_at_period_end = False
        await self._session.flush()
        await self._audit.record(
            "billing.subscription_resumed", actor_user_id=actor.id, organization_id=owner.org_id,
            resource_type="subscription", resource_id=sub.id, request=request)
        return sub

    async def portal_url(self, owner: BillingOwner, actor) -> str:
        provider = get_provider(self._settings)
        account = await self.account_for(owner)
        if account is None or not account.provider_customer_id or account.provider != provider.name:
            raise NotFoundError("No billing profile yet. Start a subscription first.")
        return await provider.create_portal_session(
            customer_id=account.provider_customer_id, return_url=self._settings.billing_portal_return_url)

    async def set_billing_owner(self, org_id: int, actor, new_owner_id: int, request: Request | None = None) -> BillingAccount:
        from app.domain.organizations.models import OrganizationMember

        member = (await self._session.execute(select(OrganizationMember).where(
            OrganizationMember.organization_id == org_id, OrganizationMember.user_id == new_owner_id))).scalar_one_or_none()
        if member is None or member.role not in ("owner", "admin"):
            raise ValidationAppError("The billing owner must be an owner or admin of the organization")
        account = await self.account_for(BillingOwner(org_id=org_id), create=True)
        account.billing_owner_user_id = new_owner_id
        await self._session.flush()
        await self._audit.record(
            "billing.owner_changed", actor_user_id=actor.id, organization_id=org_id, resource_type="billing_account",
            resource_id=account.id, details={"billing_owner_user_id": new_owner_id}, request=request)
        return account

    # ----- marketplace purchase / subscription ----------------------------
    async def _purchasable_listing(self, user, listing_id: int) -> Listing:
        """The listing, if ``user`` may buy it now. Private listings, suspended
        publishers and listings without an approved live version are not for
        sale (404, the same answer discovery gives)."""
        from app.domain.marketplace.models import Version

        row = (await self._session.execute(
            select(Listing, Publisher).join(Publisher, Publisher.id == Listing.publisher_id)
            .join(Version, Version.id == Listing.published_version_id)
            .where(Listing.id == listing_id, Listing.status == "published", Publisher.suspended.is_(False),
                   Version.status == "approved")
        )).first()
        if row is None or row[0].visibility == "private":
            raise NotFoundError("Listing not found")
        listing, publisher = row
        if listing.pricing_model == "free" or listing.price_cents <= 0:
            raise ValidationAppError("This listing is free")
        if publisher.user_id == user.id:
            raise ValidationAppError("You cannot purchase your own listing")
        return listing

    async def start_listing_checkout(self, user, listing_id: int, request: Request | None = None) -> dict:
        listing = await self._purchasable_listing(user, listing_id)
        if listing.pricing_model == "subscription":
            return await self._start_listing_subscription(user, listing, request)
        return await self._start_listing_purchase(user, listing, request)

    async def start_listing_purchase(self, user, listing_id: int, request: Request | None = None) -> dict:
        return await self.start_listing_checkout(user, listing_id, request)

    async def _start_listing_purchase(self, user, listing: Listing, request: Request | None) -> dict:
        provider = get_provider(self._settings)
        account = await self.account_for(BillingOwner(user_id=user.id), create=True)
        account = await self._repo.account_by_id(account.id, for_update=True)
        existing = (await self._session.execute(select(MarketplacePurchase).where(
            MarketplacePurchase.user_id == user.id, MarketplacePurchase.listing_id == listing.id,
            MarketplacePurchase.status.in_(("pending", "completed"))).with_for_update())).scalar_one_or_none()
        if existing is not None and existing.status == "completed":
            raise ConflictError("Already purchased")
        customer_id = await self._customer(account, provider, getattr(user, "email", None))
        metadata = {"account_id": str(account.id), "listing_id": str(listing.id)}
        session = await provider.create_payment_checkout(
            customer_id=customer_id, name=listing.name, amount_cents=listing.price_cents, currency=listing.currency,
            metadata=metadata, success_url=self._settings.billing_success_url,
            cancel_url=self._settings.billing_cancel_url, idempotency_key=f"buy:{account.id}:{uuid.uuid4().hex}")
        checkout = Checkout(account_id=account.id, kind="purchase", listing_id=listing.id, provider=provider.name,
                            provider_session_id=session.id, requested_by=user.id)
        self._session.add(checkout)
        await self._session.flush()
        if existing is None:
            self._session.add(MarketplacePurchase(
                user_id=user.id, listing_id=listing.id, checkout_id=checkout.id,
                amount_cents=listing.price_cents, currency=listing.currency))
        else:
            existing.checkout_id, existing.amount_cents, existing.currency = checkout.id, listing.price_cents, listing.currency
        await self._session.flush()
        await self._audit.record("marketplace.purchase_started", actor_user_id=user.id, resource_type="marketplace_listing",
                                 resource_id=listing.id, details={"amount_cents": listing.price_cents}, request=request)
        return {"checkout_id": checkout.id, "url": session.url, "provider": provider.name}

    async def _start_listing_subscription(self, user, listing: Listing, request: Request | None) -> dict:
        provider = get_provider(self._settings)
        account = await self.account_for(BillingOwner(user_id=user.id), create=True)
        account = await self._repo.account_by_id(account.id, for_update=True)
        live = (await self._session.execute(select(MarketplaceSubscription).where(
            MarketplaceSubscription.user_id == user.id, MarketplaceSubscription.listing_id == listing.id,
            MarketplaceSubscription.status.in_(MP_LIVE_STATUSES)).with_for_update())).scalar_one_or_none()
        if live is not None and (live.provider_subscription_id or live.status != "incomplete"):
            raise ConflictError("You already have a subscription to this listing")
        # A trial only for a first subscription to this listing (no repeated free trials).
        had_before = (await self._session.execute(select(MarketplaceSubscription.id).where(
            MarketplaceSubscription.user_id == user.id, MarketplaceSubscription.listing_id == listing.id,
            MarketplaceSubscription.provider_subscription_id.is_not(None)))).first() is not None
        trial_days = 0 if had_before else int(listing.trial_days or 0)
        customer_id = await self._customer(account, provider, getattr(user, "email", None))
        key = uuid.uuid4().hex
        checkout = Checkout(account_id=account.id, kind="listing_sub", listing_id=listing.id,
                            interval=listing.billing_interval, provider=provider.name,
                            provider_session_id=f"pending:{key}", requested_by=user.id)
        self._session.add(checkout)
        await self._session.flush()
        metadata = {"account_id": str(account.id), "marketplace_listing_id": str(listing.id),
                    "marketplace_checkout_id": str(checkout.id)}
        session = await provider.create_recurring_checkout(
            customer_id=customer_id, name=listing.name, amount_cents=listing.price_cents, currency=listing.currency,
            interval=listing.billing_interval, trial_days=trial_days, metadata=metadata,
            success_url=self._settings.billing_success_url, cancel_url=self._settings.billing_cancel_url,
            idempotency_key=f"mpsub:{account.id}:{key}")
        checkout.provider_session_id = session.id
        if live is None:
            self._session.add(MarketplaceSubscription(
                user_id=user.id, listing_id=listing.id, account_id=account.id, checkout_id=checkout.id,
                provider=provider.name, status="incomplete", interval=listing.billing_interval,
                amount_cents=listing.price_cents, currency=listing.currency, trial_days=trial_days))
        else:  # an abandoned checkout: re-point the pending row at the new session and current price
            live.checkout_id, live.provider, live.interval = checkout.id, provider.name, listing.billing_interval
            live.amount_cents, live.currency, live.trial_days = listing.price_cents, listing.currency, trial_days
            live.account_id = account.id
        await self._session.flush()
        await self._audit.record("marketplace.subscription_started", actor_user_id=user.id,
                                 resource_type="marketplace_listing", resource_id=listing.id,
                                 details={"amount_cents": listing.price_cents, "interval": listing.billing_interval,
                                          "trial_days": trial_days}, request=request)
        return {"checkout_id": checkout.id, "url": session.url, "provider": provider.name}

    async def _owned_listing_subscription(self, user_id: int, subscription_id: int) -> MarketplaceSubscription:
        sub = (await self._session.execute(select(MarketplaceSubscription).where(
            MarketplaceSubscription.id == subscription_id, MarketplaceSubscription.user_id == user_id,
        ).with_for_update())).scalar_one_or_none()
        if sub is None:
            raise NotFoundError("Subscription not found")
        if not sub.provider_subscription_id or sub.status not in ("trialing", "active", "past_due", "unpaid"):
            raise ConflictError("This subscription is not active")
        return sub

    @staticmethod
    def _mp_snapshot(sub: MarketplaceSubscription, account: BillingAccount) -> SubscriptionSnapshot:
        return SubscriptionSnapshot(
            subscription_id=sub.provider_subscription_id, customer_id=account.provider_customer_id or "",
            status=sub.status, price_id=None, quantity=1, interval=sub.interval,
            period_start=sub.current_period_start, period_end=sub.current_period_end,
            cancel_at_period_end=sub.cancel_at_period_end, canceled_at=sub.canceled_at, trial_end=sub.trial_end,
            metadata={"account_id": str(account.id), "marketplace_listing_id": str(sub.listing_id)},
        )

    async def cancel_listing_subscription(self, user, subscription_id: int, *, immediately: bool,
                                          request: Request | None = None) -> MarketplaceSubscription:
        sub = await self._owned_listing_subscription(user.id, subscription_id)
        provider = get_provider(self._settings)
        if sub.provider != provider.name:
            raise PaymentsUnavailableError("Payments are not enabled on this deployment")
        account = await self._repo.account_by_id(sub.account_id)
        local = self._mp_snapshot(sub, account)
        if immediately:
            snap = await provider.cancel_subscription_now(
                subscription_id=sub.provider_subscription_id, idempotency_key=f"mpcx:{sub.id}", local=local)
            await self._state.apply_marketplace_subscription(
                account, replace(snap, status="canceled"), sub.provider, event_at=None, deleted=True)
        else:
            await provider.set_cancel_at_period_end(
                subscription_id=sub.provider_subscription_id, cancel=True,
                idempotency_key=f"mpcxe:{sub.id}:{uuid.uuid4().hex}", local=local)
            sub.cancel_at_period_end = True
        await self._session.flush()
        await self._audit.record("marketplace.subscription_canceled", actor_user_id=user.id,
                                 resource_type="marketplace_subscription", resource_id=sub.id,
                                 details={"immediately": immediately}, request=request)
        return sub

    async def resume_listing_subscription(self, user, subscription_id: int,
                                          request: Request | None = None) -> MarketplaceSubscription:
        sub = await self._owned_listing_subscription(user.id, subscription_id)
        if not sub.cancel_at_period_end:
            raise ConflictError("The subscription is not scheduled to cancel")
        provider = get_provider(self._settings)
        if sub.provider != provider.name:
            raise PaymentsUnavailableError("Payments are not enabled on this deployment")
        account = await self._repo.account_by_id(sub.account_id)
        await provider.set_cancel_at_period_end(
            subscription_id=sub.provider_subscription_id, cancel=False,
            idempotency_key=f"mprs:{sub.id}:{uuid.uuid4().hex}", local=self._mp_snapshot(sub, account))
        sub.cancel_at_period_end = False
        await self._session.flush()
        await self._audit.record("marketplace.subscription_resumed", actor_user_id=user.id,
                                 resource_type="marketplace_subscription", resource_id=sub.id, request=request)
        return sub

    async def has_purchased(self, user_id: int, listing_id: int) -> bool:
        return (await self._session.execute(select(MarketplacePurchase.id).where(
            MarketplacePurchase.user_id == user_id, MarketplacePurchase.listing_id == listing_id,
            MarketplacePurchase.status == "completed"))).first() is not None
