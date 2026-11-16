"""Marketplace discovery (search, categories, tags, ratings) and reviews.

Only ``published`` listings of non-suspended publishers with an approved
live version are ever visible here."""
from sqlalchemy import Text, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.marketplace.models import (
    Install,
    Listing,
    ListingStatus,
    Publisher,
    Review,
    Version,
    VersionStatus,
)
from app.domain.users.models import User

_VISIBLE = (
    Listing.status == ListingStatus.published.value,
    Publisher.suspended.is_(False),
    Version.status == VersionStatus.approved.value,
)


def _escape(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class MarketplaceDiscoveryService:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _base(self):
        return (
            select(Listing, Publisher, Version)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .join(Version, Version.id == Listing.published_version_id)
            .where(*_VISIBLE)
        )

    async def search(
        self, *, q: str | None, kind: str | None, category: str | None, tag: str | None,
        verified_only: bool, pricing: str | None, min_rating: float | None, sort: str,
        offset: int, limit: int,
    ) -> list[tuple[Listing, Publisher, Version]]:
        statement = self._base()
        if q:
            pattern = _escape(q)
            statement = statement.where(
                Listing.name.ilike(pattern, escape="\\")
                | Listing.summary.ilike(pattern, escape="\\")
                | cast(Listing.tags, Text).ilike(pattern, escape="\\")
            )
        if kind:
            statement = statement.where(Listing.kind == kind)
        if category:
            statement = statement.where(Listing.category == category)
        if tag:
            statement = statement.where(Listing.tags.contains([tag.lower()]))
        if verified_only:
            statement = statement.where(Publisher.verified.is_(True))
        if pricing:
            statement = statement.where(Listing.pricing_model == pricing)
        if min_rating is not None:
            statement = statement.where(
                Listing.rating_count > 0, Listing.rating_sum >= min_rating * Listing.rating_count
            )
        order = {
            "popular": (Listing.install_count.desc(), Listing.id.desc()),
            "newest": (Listing.id.desc(),),
            "rating": (
                (Listing.rating_sum * 1.0 / func.nullif(Listing.rating_count, 0)).desc().nullslast(),
                Listing.rating_count.desc(), Listing.id.desc(),
            ),
        }[sort]
        rows = (await self._session.execute(statement.order_by(*order).offset(offset).limit(limit))).all()
        return [(l, p, v) for l, p, v in rows]

    async def categories(self) -> list[tuple[str, int]]:
        rows = (await self._session.execute(
            select(Listing.category, func.count())
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .join(Version, Version.id == Listing.published_version_id)
            .where(*_VISIBLE).group_by(Listing.category).order_by(func.count().desc(), Listing.category)
        )).all()
        return [(c, int(n)) for c, n in rows]

    async def get(self, listing_id: int) -> tuple[Listing, Publisher, Version]:
        row = (await self._session.execute(self._base().where(Listing.id == listing_id))).first()
        if row is None:
            raise NotFoundError("Listing not found")
        return row[0], row[1], row[2]

    async def approved_versions(self, listing_id: int) -> list[str]:
        return list((await self._session.execute(
            select(Version.version).where(
                Version.listing_id == listing_id, Version.status == VersionStatus.approved.value
            ).order_by(Version.id.desc())
        )).scalars())

    async def installed_listing_ids(self, user_id: int, listing_ids: list[int]) -> set[int]:
        if not listing_ids:
            return set()
        return set((await self._session.execute(
            select(Install.listing_id).where(Install.user_id == user_id, Install.listing_id.in_(listing_ids))
        )).scalars())

    # --- reviews -----------------------------------------------------------

    async def list_reviews(self, listing_id: int, offset: int, limit: int) -> list[tuple[Review, str]]:
        await self.get(listing_id)
        rows = (await self._session.execute(
            select(Review, User.username).join(User, User.id == Review.user_id)
            .where(Review.listing_id == listing_id).order_by(Review.id.desc()).offset(offset).limit(limit)
        )).all()
        return [(r, u) for r, u in rows]

    async def upsert_review(self, listing_id: int, user_id: int, rating: int, body: str) -> tuple[Review, str]:
        listing, publisher, _ = await self.get(listing_id)
        if publisher.user_id == user_id:
            raise ConflictError("You cannot review your own listing")
        if not (await self._session.execute(
            select(Install.id).where(Install.user_id == user_id, Install.listing_id == listing_id)
        )).first():
            raise ConflictError("Only users who installed a listing can review it")
        review = (await self._session.execute(
            select(Review).where(Review.listing_id == listing_id, Review.user_id == user_id).with_for_update()
        )).scalar_one_or_none()
        if review is None:
            review = Review(listing_id=listing_id, user_id=user_id, rating=rating, body=body)
            self._session.add(review)
        else:
            review.rating, review.body = rating, body
        await self._session.flush()
        await self._recompute(listing_id)
        await self._session.refresh(review)
        username = (await self._session.execute(select(User.username).where(User.id == user_id))).scalar_one()
        return review, username

    async def delete_review(self, listing_id: int, user_id: int) -> None:
        review = (await self._session.execute(
            select(Review).where(Review.listing_id == listing_id, Review.user_id == user_id)
        )).scalar_one_or_none()
        if review is None:
            raise NotFoundError("Review not found")
        await self._session.delete(review)
        await self._session.flush()
        await self._recompute(listing_id)

    async def delete_review_as_moderator(self, review_id: int) -> int:
        review = (await self._session.execute(select(Review).where(Review.id == review_id))).scalar_one_or_none()
        if review is None:
            raise NotFoundError("Review not found")
        listing_id = review.listing_id
        await self._session.delete(review)
        await self._session.flush()
        await self._recompute(listing_id)
        return listing_id

    async def _recompute(self, listing_id: int) -> None:
        total, count = (await self._session.execute(
            select(func.coalesce(func.sum(Review.rating), 0), func.count())
            .where(Review.listing_id == listing_id)
        )).one()
        await self._session.execute(
            update(Listing).where(Listing.id == listing_id)
            .values(rating_sum=int(total), rating_count=int(count), updated_at=Listing.updated_at)
        )
