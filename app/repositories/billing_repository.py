from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.billing.models import (
    LIVE_STATUSES, Adjustment, BillingAccount, BillingEvent, Checkout, Invoice, Payment, Plan,
    Subscription,
)


class BillingRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    # ----- plans ----------------------------------------------------------
    async def list_plans(self, *, active_only: bool = True) -> list[Plan]:
        stmt = select(Plan).order_by(Plan.sort_order, Plan.id)
        if active_only:
            stmt = stmt.where(Plan.is_active.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def plan_by_key(self, key: str) -> Plan | None:
        return (await self._session.execute(select(Plan).where(Plan.key == key))).scalar_one_or_none()

    async def plan_by_id(self, plan_id: int) -> Plan | None:
        return await self._session.get(Plan, plan_id)

    async def plan_by_price_id(self, price_id: str) -> tuple[Plan, str] | None:
        """(plan, interval) whose configured provider price id is ``price_id``."""
        for plan in await self.list_plans(active_only=False):
            for interval, pid in (plan.provider_price_ids or {}).items():
                if pid == price_id:
                    return plan, interval
        return None

    # ----- accounts -------------------------------------------------------
    async def account_for_user(self, user_id: int, *, for_update: bool = False) -> BillingAccount | None:
        stmt = select(BillingAccount).where(BillingAccount.user_id == user_id)
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def account_for_org(self, org_id: int, *, for_update: bool = False) -> BillingAccount | None:
        stmt = select(BillingAccount).where(BillingAccount.organization_id == org_id)
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def account_by_id(self, account_id: int, *, for_update: bool = False) -> BillingAccount | None:
        stmt = select(BillingAccount).where(BillingAccount.id == account_id)
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def account_by_customer(self, provider: str, customer_id: str) -> BillingAccount | None:
        return (await self._session.execute(select(BillingAccount).where(
            BillingAccount.provider == provider, BillingAccount.provider_customer_id == customer_id
        ))).scalar_one_or_none()

    async def ensure_account(self, *, user_id: int | None = None, org_id: int | None = None,
                             billing_owner_user_id: int | None = None) -> BillingAccount:
        """Race-safe get-or-create (unique partial indexes decide)."""
        column = BillingAccount.user_id if user_id is not None else BillingAccount.organization_id
        values = {"user_id": user_id, "organization_id": org_id, "billing_owner_user_id": billing_owner_user_id}
        await self._session.execute(pg_insert(BillingAccount).values(**values).on_conflict_do_nothing())
        await self._session.flush()
        key = user_id if user_id is not None else org_id
        return (await self._session.execute(select(BillingAccount).where(column == key))).scalar_one()

    # ----- subscriptions --------------------------------------------------
    async def live_subscription(self, account_id: int, *, for_update: bool = False) -> Subscription | None:
        stmt = select(Subscription).where(
            Subscription.account_id == account_id, Subscription.status.in_(LIVE_STATUSES)
        )
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def latest_subscription(self, account_id: int) -> Subscription | None:
        return (await self._session.execute(
            select(Subscription).where(Subscription.account_id == account_id).order_by(Subscription.id.desc()).limit(1)
        )).scalar_one_or_none()

    async def subscription_by_provider_id(self, provider: str, sub_id: str, *, for_update: bool = False) -> Subscription | None:
        stmt = select(Subscription).where(
            Subscription.provider == provider, Subscription.provider_subscription_id == sub_id
        )
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def subscription_by_id(self, sub_id: int) -> Subscription | None:
        return await self._session.get(Subscription, sub_id)

    async def due_pending_changes(self, now: datetime, limit: int = 100) -> list[Subscription]:
        return list((await self._session.execute(
            select(Subscription).where(
                Subscription.pending_plan_id.is_not(None), Subscription.current_period_end <= now,
                Subscription.status.in_(LIVE_STATUSES),
            ).limit(limit).with_for_update(skip_locked=True)
        )).scalars().all())

    async def stale_provider_subscriptions(self, before: datetime, limit: int = 100) -> list[Subscription]:
        return list((await self._session.execute(
            select(Subscription).where(
                Subscription.provider.in_(("stripe", "test")), Subscription.status.in_(LIVE_STATUSES),
                Subscription.current_period_end < before,
            ).limit(limit)
        )).scalars().all())

    # ----- checkouts ------------------------------------------------------
    async def checkout_by_session(self, provider: str, session_id: str, *, for_update: bool = False) -> Checkout | None:
        stmt = select(Checkout).where(Checkout.provider == provider, Checkout.provider_session_id == session_id)
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    # ----- invoices / payments -------------------------------------------
    async def invoices(self, account_id: int, before_id: int | None, limit: int) -> list[Invoice]:
        stmt = select(Invoice).where(Invoice.account_id == account_id)
        if before_id:
            stmt = stmt.where(Invoice.id < before_id)
        return list((await self._session.execute(stmt.order_by(Invoice.id.desc()).limit(limit))).scalars().all())

    async def invoice(self, account_id: int, invoice_id: int) -> Invoice | None:
        return (await self._session.execute(
            select(Invoice).where(Invoice.id == invoice_id, Invoice.account_id == account_id)
        )).scalar_one_or_none()

    async def invoice_by_provider_id(self, provider: str, pid: str) -> Invoice | None:
        return (await self._session.execute(select(Invoice).where(
            Invoice.provider == provider, Invoice.provider_invoice_id == pid))).scalar_one_or_none()

    async def payments(self, account_id: int, before_id: int | None, limit: int) -> list[Payment]:
        stmt = select(Payment).where(Payment.account_id == account_id)
        if before_id:
            stmt = stmt.where(Payment.id < before_id)
        return list((await self._session.execute(stmt.order_by(Payment.id.desc()).limit(limit))).scalars().all())

    async def payment(self, payment_id: int) -> Payment | None:
        return await self._session.get(Payment, payment_id)

    async def payment_by_provider_id(self, provider: str, pid: str, *, for_update: bool = False) -> Payment | None:
        stmt = select(Payment).where(Payment.provider == provider, Payment.provider_payment_id == pid)
        return (await self._session.execute(stmt.with_for_update() if for_update else stmt)).scalar_one_or_none()

    async def adjustments(self, account_id: int, limit: int = 100) -> list[Adjustment]:
        return list((await self._session.execute(
            select(Adjustment).where(Adjustment.account_id == account_id).order_by(Adjustment.id.desc()).limit(limit)
        )).scalars().all())

    async def refunded_total(self, payment_id: int) -> int:
        """Cents already refunded OR being refunded (pending/completed)."""
        return int((await self._session.execute(
            select(func.coalesce(func.sum(Adjustment.amount_cents), 0)).where(
                Adjustment.payment_id == payment_id, Adjustment.kind == "refund",
                Adjustment.status.in_(("pending", "completed")))
        )).scalar_one())

    # ----- webhook inbox --------------------------------------------------
    async def insert_event(self, **values) -> BillingEvent | None:
        """None when this (provider, event id) was already received."""
        row = (await self._session.execute(
            pg_insert(BillingEvent).values(**values).on_conflict_do_nothing().returning(BillingEvent.id)
        )).first()
        await self._session.flush()
        return None if row is None else await self._session.get(BillingEvent, row[0])

    async def event_by_provider_id(self, provider: str, event_id: str) -> BillingEvent | None:
        return (await self._session.execute(select(BillingEvent).where(
            BillingEvent.provider == provider, BillingEvent.provider_event_id == event_id))).scalar_one_or_none()

    async def claim_retryable_events(self, now: datetime, limit: int) -> list[BillingEvent]:
        return list((await self._session.execute(
            select(BillingEvent).where(
                BillingEvent.status.in_(("received", "failed")),
                (BillingEvent.next_retry_at.is_(None)) | (BillingEvent.next_retry_at <= now),
            ).order_by(BillingEvent.id).limit(limit).with_for_update(skip_locked=True)
        )).scalars().all())
