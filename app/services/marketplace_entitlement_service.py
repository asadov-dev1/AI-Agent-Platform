"""Server-side marketplace entitlements.

The single answer to "may this user install / update / run this listing?".
Access to a priced listing comes ONLY from rows the verified webhook
pipeline wrote: a ``completed`` one-time purchase, or a marketplace
subscription that is trialing/active (or past_due within the grace
window). Nothing the client sends, and no listing edit (visibility,
pricing model, price), grants access on its own:

* a free listing is open to everyone who can see it;
* the publisher always has access to their own listing;
* a priced listing needs a purchase or an entitled subscription -- what
  the user bought stays honoured if the publisher later switches the
  pricing model (a lifetime purchase is not revoked by a move to
  subscriptions) or hides the listing (``private``/``unlisted``).
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import PaymentRequiredError
from app.domain.billing.models import MarketplacePurchase, MarketplaceSubscription
from app.domain.marketplace.models import Install, Listing, Publisher

ENTITLED_SUB_STATUSES = ("trialing", "active", "past_due")


def subscription_entitled(sub: MarketplaceSubscription, settings: Settings, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if sub.status in ("trialing", "active"):
        return True
    if sub.status == "past_due":
        since = sub.past_due_since or now
        return now < since + timedelta(days=settings.billing_past_due_grace_days)
    return False


class MarketplaceEntitlementService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    async def has_purchase_or_subscription(self, user_id: int, listing_id: int) -> bool:
        if (await self._session.execute(select(MarketplacePurchase.id).where(
            MarketplacePurchase.user_id == user_id, MarketplacePurchase.listing_id == listing_id,
            MarketplacePurchase.status == "completed",
        ))).first() is not None:
            return True
        subs = (await self._session.execute(select(MarketplaceSubscription).where(
            MarketplaceSubscription.user_id == user_id, MarketplaceSubscription.listing_id == listing_id,
            MarketplaceSubscription.status.in_(ENTITLED_SUB_STATUSES),
        ))).scalars().all()
        return any(subscription_entitled(s, self._settings) for s in subs)

    async def has_access(self, user_id: int, listing: Listing, publisher_user_id: int | None = None) -> bool:
        if listing.pricing_model == "free":
            return True
        if publisher_user_id is None:
            publisher_user_id = (await self._session.execute(
                select(Publisher.user_id).where(Publisher.id == listing.publisher_id)
            )).scalar_one_or_none()
        if publisher_user_id == user_id:
            return True
        return await self.has_purchase_or_subscription(user_id, listing.id)

    async def require_access(self, user_id: int, listing: Listing, publisher_user_id: int | None = None) -> None:
        if not await self.has_access(user_id, listing, publisher_user_id):
            if listing.pricing_model == "subscription":
                raise PaymentRequiredError("This listing requires an active subscription")
            raise PaymentRequiredError("This is a paid listing: purchase it first")

    async def blocked_agent_ids(self, user_id: int, agent_ids: set[int]) -> set[int]:
        """Marketplace-managed agents among ``agent_ids`` the user may no
        longer run (subscription lapsed, purchase refunded)."""
        if not agent_ids:
            return set()
        rows = (await self._session.execute(
            select(Install.custom_agent_id, Listing, Publisher.user_id)
            .join(Listing, Listing.id == Install.listing_id)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .where(Install.user_id == user_id, Install.custom_agent_id.in_(agent_ids),
                   Listing.pricing_model != "free")
        )).all()
        blocked: set[int] = set()
        for agent_id, listing, publisher_user_id in rows:
            if not await self.has_access(user_id, listing, publisher_user_id):
                blocked.add(agent_id)
        return blocked
