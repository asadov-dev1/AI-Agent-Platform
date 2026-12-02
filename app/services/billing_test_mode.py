"""Test-mode checkout completion (BILLING_PROVIDER=test only).

Builds the events Stripe would send and delivers each one through the real
webhook pipeline with a valid signature. The client supplies ONLY a
checkout session id it already owns; the paid amount/plan come from our
own Checkout row, and the payment becomes real state only because the
signed event passes the same verification as production."""
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.test_provider import TestProvider
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthorizationError, NotFoundError, PaymentsUnavailableError
from app.repositories.billing_repository import BillingRepository
from app.services.billing_webhook_service import BillingWebhookService


async def complete_test_checkout(session: AsyncSession, user, session_id: str, settings: Settings | None = None) -> list[str]:
    settings = settings or get_settings()
    if settings.billing_provider != "test" or settings.is_production:
        raise PaymentsUnavailableError("Test checkout is not available")
    repo = BillingRepository(session)
    checkout = await repo.checkout_by_session("test", session_id)
    if checkout is None:
        raise NotFoundError("Checkout not found")
    account = await repo.account_by_id(checkout.account_id)
    if checkout.requested_by != user.id:
        raise AuthorizationError("Not your checkout")
    provider = TestProvider(settings)
    if checkout.kind == "subscription":
        plan = await repo.plan_by_id(checkout.plan_id)
        price = plan.price_cents_year if checkout.interval == "year" else plan.price_cents_month
        bodies = provider.build_completion_events(
            session_id=session_id, customer_id=account.provider_customer_id, mode="subscription",
            price_id=(plan.provider_price_ids or {}).get(checkout.interval) or f"price_test_{plan.key}_{checkout.interval}",
            quantity=checkout.seats or 1, interval=checkout.interval, amount_cents=price, currency=plan.currency,
            metadata={"account_id": str(account.id), "plan_key": plan.key, "interval": checkout.interval,
                      "seats": str(checkout.seats or 1)}, trial_days=plan.trial_days)
    elif checkout.kind == "listing_sub":
        from sqlalchemy import select
        from app.domain.billing.models import MarketplaceSubscription

        sub = (await session.execute(select(MarketplaceSubscription).where(
            MarketplaceSubscription.checkout_id == checkout.id))).scalar_one()
        if sub.provider_subscription_id is not None:
            raise NotFoundError("Checkout not found")
        bodies = provider.build_completion_events(
            session_id=session_id, customer_id=account.provider_customer_id, mode="subscription",
            price_id=f"price_test_listing_{checkout.listing_id}_{sub.interval}", quantity=1, interval=sub.interval,
            amount_cents=sub.amount_cents, currency=sub.currency, trial_days=sub.trial_days,
            metadata={"account_id": str(account.id), "marketplace_listing_id": str(checkout.listing_id),
                      "marketplace_checkout_id": str(checkout.id)})
    else:
        from sqlalchemy import select
        from app.domain.billing.models import MarketplacePurchase

        purchase = (await session.execute(select(MarketplacePurchase).where(
            MarketplacePurchase.checkout_id == checkout.id))).scalar_one()
        bodies = provider.build_completion_events(
            session_id=session_id, customer_id=account.provider_customer_id, mode="payment",
            amount_cents=purchase.amount_cents, currency=purchase.currency)
    await session.commit()
    outcomes = []
    service = BillingWebhookService(session, settings)
    for body in bodies:
        outcomes.append(await service.receive("test", body, provider.sign_payload(body)))
    return outcomes
