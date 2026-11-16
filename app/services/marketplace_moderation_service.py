"""Admin moderation of marketplace content, with audit history.

Every action writes an append-only ModerationEvent (shown to the
publisher) AND a platform AuditLog entry, and notifies the publisher.
"""
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.marketplace.models import (
    Listing,
    ListingStatus,
    ModerationEvent,
    Publisher,
    Version,
    VersionStatus,
)
from app.services.audit_service import AuditService
from app.services.marketplace_install_service import MarketplaceInstallService
from app.services.notification_service import NotificationService


class MarketplaceModerationService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._installs = MarketplaceInstallService(session)

    async def queue(self, limit: int) -> list[tuple[Version, Listing, Publisher]]:
        rows = (await self._session.execute(
            select(Version, Listing, Publisher)
            .join(Listing, Listing.id == Version.listing_id)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .where(Version.status == VersionStatus.in_review.value)
            .order_by(Version.submitted_at, Version.id).limit(limit)
        )).all()
        return [(v, l, p) for v, l, p in rows]

    async def _listing(self, listing_id: int) -> tuple[Listing, Publisher]:
        row = (await self._session.execute(
            select(Listing, Publisher).join(Publisher, Publisher.id == Listing.publisher_id)
            .where(Listing.id == listing_id).with_for_update(of=Listing)
        )).first()
        if row is None:
            raise NotFoundError("Listing not found")
        return row[0], row[1]

    async def _record(self, moderator_id: int, listing: Listing, publisher: Publisher, action: str,
                      note: str | None, version: Version | None, request: Request | None, notify: bool = True) -> None:
        self._session.add(ModerationEvent(
            listing_id=listing.id, version_id=version.id if version else None,
            actor_user_id=moderator_id, action=action, note=note,
        ))
        await AuditService(self._session).record(
            f"marketplace.{action}"[:64], actor_user_id=moderator_id,
            resource_type="marketplace_listing", resource_id=listing.id,
            details={"version": version.version if version else None, "note": note}, request=request,
        )
        if notify:
            await NotificationService(self._session).notify(
                publisher.user_id, kind="marketplace.moderation",
                title=f"'{listing.name}': {action.replace('_', ' ')}", body=note or "",
                resource_type="marketplace_listing", resource_id=listing.id,
            )
        await self._session.flush()

    async def review_version(self, version_id: int, moderator_id: int, *, approve: bool, note: str | None,
                             request: Request | None = None) -> tuple[Version, Listing]:
        version = (await self._session.execute(
            select(Version).where(Version.id == version_id).with_for_update()
        )).scalar_one_or_none()
        if version is None:
            raise NotFoundError("Version not found")
        listing, publisher = await self._listing(version.listing_id)
        if version.status != VersionStatus.in_review.value:
            raise ConflictError("This version is not awaiting review")
        if not approve and not note:
            raise ValidationAppError("A rejection needs a note explaining why")
        version.review_note = note
        if approve:
            version.status = VersionStatus.approved.value
            # Only an available listing goes live; a suspended/removed one
            # keeps the approval until it is restored.
            if listing.status in (ListingStatus.draft.value, ListingStatus.published.value) and not publisher.suspended:
                listing.status = ListingStatus.published.value
                listing.published_version_id = version.id
        else:
            version.status = VersionStatus.rejected.value
        await self._record(moderator_id, listing, publisher, "approved" if approve else "rejected", note, version, request)
        await self._session.refresh(version)
        await self._session.refresh(listing)
        return version, listing

    async def suspend_listing(self, listing_id: int, moderator_id: int, note: str, request: Request | None = None) -> Listing:
        listing, publisher = await self._listing(listing_id)
        if listing.status in (ListingStatus.suspended.value, ListingStatus.removed.value):
            raise ConflictError(f"Listing is already {listing.status}")
        listing.status = ListingStatus.suspended.value
        await self._session.flush()
        affected = await self._installs.suspend_listing_installs(listing.id)
        await self._record(moderator_id, listing, publisher, "suspended", f"{note} ({affected} installs suspended)"[:500], None, request)
        await self._session.refresh(listing)
        return listing

    async def restore_listing(self, listing_id: int, moderator_id: int, note: str, request: Request | None = None) -> Listing:
        listing, publisher = await self._listing(listing_id)
        if listing.status != ListingStatus.suspended.value:
            raise ConflictError("Only a suspended listing can be restored")
        listing.status = (
            ListingStatus.published.value if listing.published_version_id else ListingStatus.draft.value
        )
        await self._session.flush()
        restored = await self._installs.restore_installs(listing_id=listing.id)
        await self._record(moderator_id, listing, publisher, "restored", f"{note} ({restored} installs restored)"[:500], None, request)
        await self._session.refresh(listing)
        return listing

    async def remove_listing(self, listing_id: int, moderator_id: int, note: str, request: Request | None = None) -> Listing:
        listing, publisher = await self._listing(listing_id)
        if listing.status == ListingStatus.removed.value:
            raise ConflictError("Listing is already removed")
        listing.status = ListingStatus.removed.value
        listing.published_version_id = None
        await self._session.flush()
        await self._installs.suspend_listing_installs(listing.id)
        await self._record(moderator_id, listing, publisher, "removed", note, None, request)
        await self._session.refresh(listing)
        return listing

    async def set_publisher_suspended(self, publisher_id: int, moderator_id: int, suspended: bool, note: str,
                                      request: Request | None = None) -> Publisher:
        publisher = (await self._session.execute(
            select(Publisher).where(Publisher.id == publisher_id).with_for_update()
        )).scalar_one_or_none()
        if publisher is None:
            raise NotFoundError("Publisher not found")
        if publisher.suspended == suspended:
            raise ConflictError("Publisher is already in that state")
        publisher.suspended = suspended
        await self._session.flush()
        if suspended:
            await self._installs.suspend_publisher_installs(publisher.id)
        else:
            await self._installs.restore_installs(publisher_id=publisher.id)
        await AuditService(self._session).record(
            "marketplace.publisher_suspended" if suspended else "marketplace.publisher_restored",
            actor_user_id=moderator_id, resource_type="marketplace_publisher", resource_id=publisher.id,
            details={"note": note}, request=request,
        )
        await NotificationService(self._session).notify(
            publisher.user_id, kind="marketplace.moderation",
            title="Your publisher account was " + ("suspended" if suspended else "restored"), body=note,
            resource_type="marketplace_publisher", resource_id=publisher.id,
        )
        return publisher

    async def set_verified(self, publisher_id: int, moderator_id: int, verified: bool, note: str,
                           request: Request | None = None) -> Publisher:
        publisher = (await self._session.execute(
            select(Publisher).where(Publisher.id == publisher_id).with_for_update()
        )).scalar_one_or_none()
        if publisher is None:
            raise NotFoundError("Publisher not found")
        publisher.verified = verified
        await AuditService(self._session).record(
            "marketplace.publisher_verified" if verified else "marketplace.publisher_unverified",
            actor_user_id=moderator_id, resource_type="marketplace_publisher", resource_id=publisher.id,
            details={"note": note}, request=request,
        )
        await self._session.flush()
        return publisher

    async def history(self, listing_id: int) -> list[ModerationEvent]:
        return list((await self._session.execute(
            select(ModerationEvent).where(ModerationEvent.listing_id == listing_id)
            .order_by(ModerationEvent.id.desc()).limit(500)
        )).scalars().all())

    async def list_publishers(self, limit: int, offset: int) -> list[Publisher]:
        return list((await self._session.execute(
            select(Publisher).order_by(Publisher.id).offset(offset).limit(limit)
        )).scalars().all())
