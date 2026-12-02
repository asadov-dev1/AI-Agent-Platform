"""Read side of marketplace commerce: buyer purchase/subscription history
and receipts, publisher sales, earnings and subscribers, and platform
commission totals. Every query is scoped to the caller (buyer user id, or
the caller's own publisher profile); publishers never see buyer identity.
Writes live in BillingService / BillingStateService."""
from html import escape

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.domain.billing.models import (
    Invoice, MarketplacePurchase, MarketplaceSubscription, Payment, PublisherRevenueEntry,
)
from app.domain.marketplace.models import Listing, Publisher
from app.services.billing_invoice_render import money


def _purchase_view(p: MarketplacePurchase, listing: Listing, payment: Payment | None) -> dict:
    return {
        "id": p.id, "listing_id": listing.id, "listing_slug": listing.slug, "listing_name": listing.name,
        "status": p.status, "amount_cents": p.amount_cents, "currency": p.currency,
        "amount_refunded_cents": payment.amount_refunded_cents if payment else 0,
        "created_at": p.created_at, "completed_at": p.completed_at,
    }


def _subscription_view(s: MarketplaceSubscription, listing: Listing) -> dict:
    return {
        "id": s.id, "listing_id": listing.id, "listing_slug": listing.slug, "listing_name": listing.name,
        "status": s.status, "interval": s.interval, "amount_cents": s.amount_cents, "currency": s.currency,
        "trial_end": s.trial_end, "current_period_end": s.current_period_end,
        "cancel_at_period_end": s.cancel_at_period_end, "canceled_at": s.canceled_at, "created_at": s.created_at,
    }


class MarketplaceCommerceService:
    def __init__(self, session: AsyncSession):
        self._session = session

    # ----- buyer ---------------------------------------------------------
    async def buyer_purchases(self, user_id: int, before_id: int | None, limit: int) -> list[dict]:
        stmt = (select(MarketplacePurchase, Listing, Payment)
                .join(Listing, Listing.id == MarketplacePurchase.listing_id)
                .outerjoin(Payment, Payment.id == MarketplacePurchase.payment_id)
                .where(MarketplacePurchase.user_id == user_id, MarketplacePurchase.status != "pending"))
        if before_id:
            stmt = stmt.where(MarketplacePurchase.id < before_id)
        rows = (await self._session.execute(stmt.order_by(MarketplacePurchase.id.desc()).limit(limit))).all()
        return [_purchase_view(p, listing, pay) for p, listing, pay in rows]

    async def buyer_subscriptions(self, user_id: int) -> list[dict]:
        rows = (await self._session.execute(
            select(MarketplaceSubscription, Listing).join(Listing, Listing.id == MarketplaceSubscription.listing_id)
            .where(MarketplaceSubscription.user_id == user_id,
                   MarketplaceSubscription.provider_subscription_id.is_not(None))
            .order_by(MarketplaceSubscription.id.desc()).limit(200)
        )).all()
        return [_subscription_view(s, listing) for s, listing in rows]

    async def subscription_invoices(self, user_id: int, subscription_id: int) -> list[Invoice]:
        """Invoices of one of the caller's listing subscriptions (the provider
        subscription id links them; the account check keeps it the caller's)."""
        sub = (await self._session.execute(select(MarketplaceSubscription).where(
            MarketplaceSubscription.id == subscription_id, MarketplaceSubscription.user_id == user_id,
        ))).scalar_one_or_none()
        if sub is None:
            raise NotFoundError("Subscription not found")
        rows = (await self._session.execute(
            select(Invoice).join(PublisherRevenueEntry, PublisherRevenueEntry.invoice_id == Invoice.id)
            .where(PublisherRevenueEntry.subscription_id == sub.id, Invoice.account_id == sub.account_id)
            .order_by(Invoice.id.desc()).limit(100)
        )).scalars().all()
        return list(rows)

    async def purchase_receipt_html(self, user_id: int, purchase_id: int) -> tuple[str, str]:
        row = (await self._session.execute(
            select(MarketplacePurchase, Listing, Payment)
            .join(Listing, Listing.id == MarketplacePurchase.listing_id)
            .outerjoin(Payment, Payment.id == MarketplacePurchase.payment_id)
            .where(MarketplacePurchase.id == purchase_id, MarketplacePurchase.user_id == user_id,
                   MarketplacePurchase.status != "pending")
        )).first()
        if row is None:
            raise NotFoundError("Purchase not found")
        p, listing, payment = row
        refunded = payment.amount_refunded_cents if payment else 0
        number = f"MP-{p.id:06d}"
        day = p.completed_at.strftime("%Y-%m-%d") if p.completed_at else "-"
        html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Receipt {number}</title>
<style>body{{font:14px system-ui,sans-serif;max-width:720px;margin:2rem auto;color:#111}}
table{{width:100%;border-collapse:collapse;margin:1rem 0}}td{{padding:.4rem;border-bottom:1px solid #ddd}}
.n{{text-align:right}}.muted{{color:#555}}</style></head><body>
<h1>Receipt {number}</h1><p class="muted">Status: {escape(p.status)} &middot; Paid {escape(day)}</p>
<p>Billed to: account #{int(user_id)}</p>
<table><tr><td>{escape(listing.name)} (one-time purchase)</td><td class="n">{escape(money(p.amount_cents, p.currency))}</td></tr>
<tr><td><b>Total paid</b></td><td class="n"><b>{escape(money(p.amount_cents, p.currency))}</b></td></tr>
<tr><td>Refunded</td><td class="n">{escape(money(refunded, p.currency))}</td></tr></table>
</body></html>"""
        return number, html

    # ----- publisher -----------------------------------------------------
    async def _publisher_id(self, user_id: int) -> int | None:
        return (await self._session.execute(
            select(Publisher.id).where(Publisher.user_id == user_id))).scalar_one_or_none()

    async def publisher_sales(self, user_id: int, before_id: int | None, limit: int) -> list[dict]:
        publisher_id = await self._publisher_id(user_id)
        if publisher_id is None:
            return []
        stmt = (select(PublisherRevenueEntry, Listing).join(Listing, Listing.id == PublisherRevenueEntry.listing_id)
                .where(PublisherRevenueEntry.publisher_id == publisher_id))
        if before_id:
            stmt = stmt.where(PublisherRevenueEntry.id < before_id)
        rows = (await self._session.execute(stmt.order_by(PublisherRevenueEntry.id.desc()).limit(limit))).all()
        return [{
            "id": e.id, "listing_id": listing.id, "listing_name": listing.name,
            "kind": "subscription" if e.subscription_id else "purchase",
            "gross_cents": e.gross_cents, "fee_cents": e.fee_cents, "net_cents": e.net_cents,
            "fee_bps": e.fee_bps, "currency": e.currency, "status": e.status,
            "created_at": e.created_at, "reversed_at": e.reversed_at,
        } for e, listing in rows]

    async def publisher_subscriptions(self, user_id: int) -> dict:
        publisher_id = await self._publisher_id(user_id)
        if publisher_id is None:
            return {"by_listing": [], "subscriptions": []}
        counts = (await self._session.execute(
            select(Listing.id, Listing.name, MarketplaceSubscription.status, func.count(MarketplaceSubscription.id))
            .join(MarketplaceSubscription, MarketplaceSubscription.listing_id == Listing.id)
            .where(Listing.publisher_id == publisher_id, MarketplaceSubscription.provider_subscription_id.is_not(None))
            .group_by(Listing.id, Listing.name, MarketplaceSubscription.status)
        )).all()
        by_listing: dict[int, dict] = {}
        for listing_id, name, status, count in counts:
            item = by_listing.setdefault(listing_id, {"listing_id": listing_id, "listing_name": name,
                                                      "active": 0, "trialing": 0, "past_due": 0, "ended": 0})
            key = status if status in ("active", "trialing", "past_due") else "ended"
            item[key] += int(count)
        rows = (await self._session.execute(
            select(MarketplaceSubscription, Listing).join(Listing, Listing.id == MarketplaceSubscription.listing_id)
            .where(Listing.publisher_id == publisher_id, MarketplaceSubscription.provider_subscription_id.is_not(None))
            .order_by(MarketplaceSubscription.id.desc()).limit(200)
        )).all()
        # Buyer identity is deliberately omitted: subscribers are customers of the platform.
        return {"by_listing": list(by_listing.values()),
                "subscriptions": [_subscription_view(s, listing) for s, listing in rows]}

    # ----- platform ------------------------------------------------------
    async def commission_summary(self) -> list[dict]:
        rows = (await self._session.execute(
            select(PublisherRevenueEntry.currency, PublisherRevenueEntry.status,
                   func.coalesce(func.sum(PublisherRevenueEntry.gross_cents), 0),
                   func.coalesce(func.sum(PublisherRevenueEntry.fee_cents), 0),
                   func.coalesce(func.sum(PublisherRevenueEntry.net_cents), 0),
                   func.count(PublisherRevenueEntry.id))
            .group_by(PublisherRevenueEntry.currency, PublisherRevenueEntry.status)
        )).all()
        out: dict[str, dict] = {}
        for currency, status, gross, fee, net, count in rows:
            item = out.setdefault(currency, {"currency": currency, "gross_cents": 0, "commission_cents": 0,
                                             "publisher_net_cents": 0, "reversed_gross_cents": 0, "entries": 0})
            if status == "accrued":
                item["gross_cents"] += int(gross)
                item["commission_cents"] += int(fee)
                item["publisher_net_cents"] += int(net)
            else:
                item["reversed_gross_cents"] += int(gross)
            item["entries"] += int(count)
        return list(out.values())
