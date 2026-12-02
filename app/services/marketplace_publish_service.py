"""Developer publishing lifecycle: publisher identity, listings,
versions (draft -> in_review -> approved/rejected -> yanked), release
selection and rollback, and publisher analytics.

Invariants:
* every method takes the acting user and resolves the publisher from it,
  so a publisher can only ever touch their own listings (other
  publishers' rows are indistinguishable from missing: 404);
* a submitted version is immutable (content_hash pins it);
* the only way a version becomes live is moderator approval, or the
  publisher re-selecting a version a moderator already approved
  (rollback).
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.marketplace.models import (
    Install,
    Listing,
    ListingStatus,
    ModerationEvent,
    Publisher,
    UsageEvent,
    Version,
    VersionStatus,
)
from app.marketplace.manifest import (
    content_hash,
    is_valid_slug,
    parse_semver,
    validate_package,
)
from app.services.audit_service import AuditService
from app.services.marketplace_install_service import MarketplaceInstallService

_MAX_LISTINGS_PER_PUBLISHER = 50
_MAX_VERSIONS_PER_LISTING = 200


def _clean_tags(tags: list[str]) -> list[str]:
    cleaned = []
    for tag in tags:
        tag = tag.strip().lower()
        if not (2 <= len(tag) <= 24) or not all(c.isalnum() or c == "-" for c in tag):
            raise ValidationAppError(f"Invalid tag: {tag[:30]!r}")
        if tag not in cleaned:
            cleaned.append(tag)
    return cleaned


SUPPORTED_CURRENCIES = ("USD", "EUR", "GBP", "CAD", "AUD", "NZD", "CHF", "SEK", "NOK", "DKK", "SGD")
MIN_PRICE_CENTS = 50  # the provider's smallest chargeable amount for these currencies


class MarketplacePublishService:
    def __init__(self, session: AsyncSession):
        self._session = session

    # --- publisher identity ------------------------------------------------

    async def get_publisher(self, user_id: int) -> Publisher:
        publisher = (await self._session.execute(
            select(Publisher).where(Publisher.user_id == user_id)
        )).scalar_one_or_none()
        if publisher is None:
            raise NotFoundError("You are not registered as a publisher")
        return publisher

    async def _active_publisher(self, user_id: int) -> Publisher:
        publisher = await self.get_publisher(user_id)
        if publisher.suspended:
            raise ConflictError("This publisher account is suspended")
        return publisher

    async def register_publisher(
        self, user_id: int, *, slug: str, display_name: str, website: str | None, bio: str | None = None,
    ) -> Publisher:
        if (await self._session.execute(
            select(Publisher.id).where(Publisher.user_id == user_id)
        )).first():
            raise ConflictError("You are already registered as a publisher")
        publisher = Publisher(user_id=user_id, slug=slug, display_name=display_name, website=website, bio=bio)
        self._session.add(publisher)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError("That publisher slug is taken") from exc
        return publisher

    async def update_publisher(self, user_id: int, changes: dict) -> Publisher:
        publisher = await self._active_publisher(user_id)
        for key, value in changes.items():
            setattr(publisher, key, value)
        await self._session.flush()
        return publisher

    # --- listings ----------------------------------------------------------

    async def _owned_listing(self, listing_id: int, user_id: int, *, for_update: bool = False) -> tuple[Listing, Publisher]:
        statement = (
            select(Listing, Publisher)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .where(Listing.id == listing_id, Publisher.user_id == user_id)
        )
        if for_update:
            statement = statement.with_for_update(of=Listing)
        row = (await self._session.execute(statement)).first()
        if row is None:
            raise NotFoundError("Listing not found")
        return row[0], row[1]

    async def create_listing(self, user_id: int, data: dict) -> Listing:
        publisher = await self._active_publisher(user_id)
        if not is_valid_slug(data["slug"]):
            raise ValidationAppError("Slug must be 3-64 lowercase letters, digits or hyphens")
        count = (await self._session.execute(
            select(func.count()).select_from(Listing).where(
                Listing.publisher_id == publisher.id, Listing.status != ListingStatus.removed.value
            )
        )).scalar_one()
        if count >= _MAX_LISTINGS_PER_PUBLISHER:
            raise ConflictError(f"At most {_MAX_LISTINGS_PER_PUBLISHER} listings per publisher")
        data = self._normalized_pricing(data)
        listing = Listing(publisher_id=publisher.id, **{**data, "tags": _clean_tags(data["tags"])})
        self._session.add(listing)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError("That listing slug is taken") from exc
        await self._event(listing.id, None, user_id, "created")
        return listing

    @staticmethod
    def _normalized_pricing(data: dict) -> dict:
        """Validates pricing and clears fields the model does not use. Raises
        on contradictions instead of silently repricing."""
        model, cents = data["pricing_model"], int(data.get("price_cents") or 0)
        currency = (data.get("currency") or "USD").upper()
        if currency not in SUPPORTED_CURRENCIES:
            raise ValidationAppError("Unsupported currency. Use one of: " + ", ".join(SUPPORTED_CURRENCIES))
        if model == "free":
            if cents != 0:
                raise ValidationAppError("A free listing must have price_cents 0")
            if data.get("trial_days"):
                raise ValidationAppError("Only subscription listings can offer a trial")
            return {**data, "price_cents": 0, "billing_interval": None, "trial_days": 0, "currency": currency}
        if cents < MIN_PRICE_CENTS:
            raise ValidationAppError(f"A priced listing needs price_cents >= {MIN_PRICE_CENTS}")
        if model == "paid":
            if data.get("trial_days"):
                raise ValidationAppError("Only subscription listings can offer a trial")
            return {**data, "billing_interval": None, "trial_days": 0, "currency": currency}
        return {**data, "billing_interval": data.get("billing_interval") or "month",
                "trial_days": int(data.get("trial_days") or 0), "currency": currency}

    async def update_listing(self, listing_id: int, user_id: int, changes: dict) -> Listing:
        listing, publisher = await self._owned_listing(listing_id, user_id, for_update=True)
        if publisher.suspended or listing.status in (ListingStatus.suspended.value, ListingStatus.removed.value):
            raise ConflictError("This listing cannot be edited while suspended or removed")
        if "tags" in changes and changes["tags"] is not None:
            changes["tags"] = _clean_tags(changes["tags"])
        pricing_keys = ("pricing_model", "price_cents", "currency", "billing_interval", "trial_days")
        normalized: dict = {}
        if any(changes.get(k) is not None for k in pricing_keys):
            model = changes.get("pricing_model") or listing.pricing_model
            current = {k: getattr(listing, k) for k in pricing_keys}
            if model != listing.pricing_model:
                # Moving models: start from that model's defaults, not the old model's fields.
                current.update(price_cents=0, billing_interval=None, trial_days=0)
            merged = {**current, **{k: v for k, v in changes.items() if k in pricing_keys and v is not None},
                      "pricing_model": model}
            if listing.pricing_model == "subscription" and model != "subscription":
                await self._ensure_no_live_subscribers(listing.id)
            # Existing buyers/subscribers keep the price they paid (snapshotted on
            # their purchase/subscription rows); new terms apply to new checkouts only.
            normalized = self._normalized_pricing(merged)
        for key, value in changes.items():
            if value is not None and key not in pricing_keys:
                setattr(listing, key, value)
        for key in pricing_keys:
            if key in normalized:
                setattr(listing, key, normalized[key])
        await self._session.flush()
        await self._session.refresh(listing)
        return listing

    async def _ensure_no_live_subscribers(self, listing_id: int) -> None:
        from app.domain.billing.models import MarketplaceSubscription

        live = (await self._session.execute(select(func.count()).select_from(MarketplaceSubscription).where(
            MarketplaceSubscription.listing_id == listing_id,
            MarketplaceSubscription.status.in_(("trialing", "active", "past_due", "unpaid")),
        ))).scalar_one()
        if live:
            raise ConflictError(
                f"This listing has {live} active subscriber(s); it cannot leave the subscription model "
                "until those subscriptions end")

    async def list_listings(self, user_id: int, *, offset: int, limit: int) -> list[Listing]:
        publisher = await self.get_publisher(user_id)
        return list((await self._session.execute(
            select(Listing).where(Listing.publisher_id == publisher.id)
            .order_by(Listing.id.desc()).offset(offset).limit(limit)
        )).scalars().all())

    async def get_listing(self, listing_id: int, user_id: int) -> Listing:
        return (await self._owned_listing(listing_id, user_id))[0]

    async def delete_listing(self, listing_id: int, user_id: int) -> None:
        listing, _ = await self._owned_listing(listing_id, user_id, for_update=True)
        if listing.install_count > 0 or listing.status in (
            ListingStatus.published.value, ListingStatus.suspended.value
        ):
            raise ConflictError("Only an unpublished listing with no installs can be deleted")
        await self._session.delete(listing)
        await self._session.flush()

    # --- versions ----------------------------------------------------------

    async def list_versions(self, listing_id: int, user_id: int) -> list[Version]:
        await self._owned_listing(listing_id, user_id)
        return list((await self._session.execute(
            select(Version).where(Version.listing_id == listing_id).order_by(Version.id.desc())
        )).scalars().all())

    async def _owned_version(self, listing: Listing, version_id: int) -> Version:
        version = (await self._session.execute(
            select(Version).where(Version.id == version_id, Version.listing_id == listing.id)
            .with_for_update()
        )).scalar_one_or_none()
        if version is None:
            raise NotFoundError("Version not found")
        return version

    async def get_version(self, listing_id: int, version_id: int, user_id: int) -> Version:
        listing, _ = await self._owned_listing(listing_id, user_id)
        return await self._owned_version(listing, version_id)

    async def create_version(self, listing_id: int, user_id: int, data: dict) -> Version:
        listing, publisher = await self._owned_listing(listing_id, user_id, for_update=True)
        if publisher.suspended or listing.status in (ListingStatus.suspended.value, ListingStatus.removed.value):
            raise ConflictError("This listing cannot receive versions while suspended or removed")
        number = parse_semver(data["version"])
        existing = list((await self._session.execute(
            select(Version.version).where(Version.listing_id == listing.id)
        )).scalars().all())
        if len(existing) >= _MAX_VERSIONS_PER_LISTING:
            raise ConflictError("Too many versions")
        if existing and number <= max(parse_semver(v) for v in existing):
            raise ConflictError("A new version must be higher than every existing version")
        if await self._has_open_draft(listing.id):
            raise ConflictError("Finish or discard the current draft or in-review version first")
        package = validate_package(
            listing.kind, data["content"], data["capabilities"], data["min_platform_version"]
        )
        version = Version(
            listing_id=listing.id, version=data["version"], status=VersionStatus.draft.value,
            changelog=data["changelog"], capabilities=package["capabilities"],
            risk_level=package["risk_level"], min_platform_version=data["min_platform_version"],
            content=package["content"],
        )
        self._session.add(version)
        await self._session.flush()
        await self._session.refresh(version)
        return version

    async def _has_open_draft(self, listing_id: int) -> bool:
        return (await self._session.execute(
            select(Version.id).where(
                Version.listing_id == listing_id,
                Version.status.in_([VersionStatus.draft.value, VersionStatus.in_review.value]),
            ).limit(1)
        )).first() is not None

    async def update_version(self, listing_id: int, version_id: int, user_id: int, changes: dict) -> Version:
        listing, _ = await self._owned_listing(listing_id, user_id)
        version = await self._owned_version(listing, version_id)
        if version.status != VersionStatus.draft.value:
            raise ConflictError("Only a draft version can be edited; submitted versions are immutable")
        if changes.get("changelog") is not None:
            version.changelog = changes["changelog"]
        if changes.get("min_platform_version") is not None:
            version.min_platform_version = changes["min_platform_version"]
        if changes.get("content") is not None or changes.get("capabilities") is not None:
            package = validate_package(
                listing.kind,
                changes["content"] if changes.get("content") is not None else version.content,
                changes["capabilities"] if changes.get("capabilities") is not None else version.capabilities,
                version.min_platform_version,
            )
            version.content = package["content"]
            version.capabilities = package["capabilities"]
            version.risk_level = package["risk_level"]
        await self._session.flush()
        await self._session.refresh(version)
        return version

    async def discard_draft(self, listing_id: int, version_id: int, user_id: int) -> None:
        listing, _ = await self._owned_listing(listing_id, user_id)
        version = await self._owned_version(listing, version_id)
        if version.status != VersionStatus.draft.value:
            raise ConflictError("Only a draft version can be discarded")
        await self._session.delete(version)
        await self._session.flush()

    async def submit_version(self, listing_id: int, version_id: int, user_id: int, request: Request | None = None) -> Version:
        listing, publisher = await self._owned_listing(listing_id, user_id, for_update=True)
        if publisher.suspended or listing.status in (ListingStatus.suspended.value, ListingStatus.removed.value):
            raise ConflictError("This listing cannot be submitted while suspended or removed")
        version = await self._owned_version(listing, version_id)
        if version.status != VersionStatus.draft.value:
            raise ConflictError("Only a draft version can be submitted")
        # Re-validate: the platform's rules may have moved since the draft was saved.
        package = validate_package(listing.kind, version.content, version.capabilities, version.min_platform_version)
        version.content = package["content"]
        version.capabilities = package["capabilities"]
        version.risk_level = package["risk_level"]
        version.content_hash = content_hash(version.content, version.capabilities)
        version.status = VersionStatus.in_review.value
        version.submitted_at = datetime.now(timezone.utc)
        await self._session.flush()
        await self._event(listing.id, version.id, user_id, "submitted", version.version)
        await AuditService(self._session).record(
            "marketplace.version_submitted", actor_user_id=user_id, resource_type="marketplace_version",
            resource_id=version.id, details={"listing_id": listing.id, "version": version.version},
            request=request,
        )
        await self._session.refresh(version)
        return version

    async def rollback(self, listing_id: int, user_id: int, version_id: int, request: Request | None = None) -> Listing:
        """Re-selects an already-approved earlier version as the live one.
        No re-review is needed: that exact content was approved."""
        listing, publisher = await self._owned_listing(listing_id, user_id, for_update=True)
        if publisher.suspended or listing.status != ListingStatus.published.value:
            raise ConflictError("Only a published listing can be rolled back")
        version = await self._owned_version(listing, version_id)
        if version.status != VersionStatus.approved.value:
            raise ConflictError("Only an approved version can be made live")
        if listing.published_version_id == version.id:
            raise ConflictError("That version is already live")
        listing.published_version_id = version.id
        await self._session.flush()
        await self._event(listing.id, version.id, user_id, "rolled_back", version.version)
        await AuditService(self._session).record(
            "marketplace.rollback", actor_user_id=user_id, resource_type="marketplace_listing",
            resource_id=listing.id, details={"version": version.version}, request=request,
        )
        await self._session.refresh(listing)
        return listing

    async def yank_version(self, listing_id: int, version_id: int, user_id: int, note: str | None, request: Request | None = None) -> Version:
        """Withdraws a version (e.g. a bad release). Installs running it
        are suspended until they update; if it was live, the newest other
        approved version becomes live, or the listing goes back to draft."""
        listing, _ = await self._owned_listing(listing_id, user_id, for_update=True)
        version = await self._owned_version(listing, version_id)
        if version.status != VersionStatus.approved.value:
            raise ConflictError("Only an approved version can be yanked")
        version.status = VersionStatus.yanked.value
        version.review_note = (note or version.review_note)
        if listing.published_version_id == version.id:
            replacement = (await self._session.execute(
                select(Version).where(
                    Version.listing_id == listing.id, Version.status == VersionStatus.approved.value,
                    Version.id != version.id,
                ).order_by(Version.id.desc()).limit(1)
            )).scalar_one_or_none()
            listing.published_version_id = replacement.id if replacement else None
            if replacement is None and listing.status == ListingStatus.published.value:
                listing.status = ListingStatus.draft.value
        await self._session.flush()
        await MarketplaceInstallService(self._session).suspend_installs_on_version(version.id)
        await self._event(listing.id, version.id, user_id, "yanked", note)
        await AuditService(self._session).record(
            "marketplace.version_yanked", actor_user_id=user_id, resource_type="marketplace_version",
            resource_id=version.id, details={"listing_id": listing.id}, request=request,
        )
        await self._session.refresh(version)
        return version

    async def history(self, listing_id: int, user_id: int) -> list[ModerationEvent]:
        await self._owned_listing(listing_id, user_id)
        return list((await self._session.execute(
            select(ModerationEvent).where(ModerationEvent.listing_id == listing_id)
            .order_by(ModerationEvent.id.desc()).limit(200)
        )).scalars().all())

    async def _event(self, listing_id: int, version_id: int | None, actor: int | None, action: str, note: str | None = None) -> None:
        self._session.add(ModerationEvent(
            listing_id=listing_id, version_id=version_id, actor_user_id=actor, action=action,
            note=(note or None) and note[:500],
        ))
        await self._session.flush()

    # --- analytics ---------------------------------------------------------

    async def analytics(self, user_id: int) -> dict:
        publisher = await self.get_publisher(user_id)
        since = datetime.now(timezone.utc) - timedelta(days=30)
        listings = list((await self._session.execute(
            select(Listing).where(Listing.publisher_id == publisher.id).order_by(Listing.id)
        )).scalars().all())
        active = dict((await self._session.execute(
            select(Install.listing_id, func.count()).join(Listing, Listing.id == Install.listing_id)
            .where(Listing.publisher_id == publisher.id, Install.status == "enabled")
            .group_by(Install.listing_id)
        )).all())
        usage: dict[int, dict[str, int]] = {}
        for listing_id, event, units in (await self._session.execute(
            select(UsageEvent.listing_id, UsageEvent.event, func.sum(UsageEvent.units))
            .where(UsageEvent.publisher_id == publisher.id, UsageEvent.created_at >= since)
            .group_by(UsageEvent.listing_id, UsageEvent.event)
        )).all():
            usage.setdefault(listing_id, {})[event] = int(units)
        day = func.date_trunc("day", UsageEvent.created_at)
        daily = [
            {"day": d.date().isoformat(), "units": int(u)}
            for d, u in (await self._session.execute(
                select(day, func.sum(UsageEvent.units))
                .where(UsageEvent.publisher_id == publisher.id, UsageEvent.created_at >= since)
                .group_by(day).order_by(day)
            )).all()
        ]
        return {
            "listings": [
                {
                    "listing_id": l.id, "name": l.name, "status": l.status,
                    "active_installs": int(active.get(l.id, 0)), "total_installs": l.install_count,
                    "rating_average": round(l.rating_sum / l.rating_count, 2) if l.rating_count else None,
                    "rating_count": l.rating_count, "usage_30d": usage.get(l.id, {}),
                }
                for l in listings
            ],
            "daily_usage_30d": daily,
        }
