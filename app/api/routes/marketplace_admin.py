"""Admin moderation of the marketplace. Needs the
``admin:marketplace:moderate`` permission; closed to API keys."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_permission
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.routes.marketplace_publisher import own_listing, publisher_response, version_detail
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.marketplace import (
    ModerationAction,
    ModerationDecision,
    ModerationEventResponse,
    OwnListingResponse,
    PublisherBrief,
    PublisherResponse,
    QueueItem,
    ReportedReviewResponse,
    VersionDetail,
)
from app.services.marketplace_discovery_service import MarketplaceDiscoveryService
from app.services.marketplace_moderation_service import MarketplaceModerationService

router = APIRouter(prefix="/api/v1/admin/marketplace", tags=["marketplace-admin"])
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
Moderator = Depends(require_permission(Permission.admin_marketplace_moderate))


@router.get("/queue", response_model=list[QueueItem])
async def queue(limit: int = Query(default=50, ge=1, le=100), _m: User = Moderator,
                session: AsyncSession = Depends(get_db_session)) -> list[QueueItem]:
    return [
        QueueItem(
            version=version_detail(v), listing=own_listing(l),
            publisher=PublisherBrief(slug=p.slug, display_name=p.display_name, verified=p.verified),
        )
        for v, l, p in await MarketplaceModerationService(session).queue(limit)
    ]


@router.post("/versions/{version_id}/review", response_model=VersionDetail)
async def review_version(version_id: IdPath, payload: ModerationDecision, request: Request,
                         moderator: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> VersionDetail:
    version, _ = await MarketplaceModerationService(session).review_version(
        version_id, moderator.id, approve=payload.approve, note=payload.note, request=request
    )
    response = version_detail(version)
    await session.commit()
    return response


async def _listing_action(session, name: str, listing_id: int, moderator: User, note: str, request: Request) -> OwnListingResponse:
    listing = await getattr(MarketplaceModerationService(session), name)(listing_id, moderator.id, note, request=request)
    response = own_listing(listing)
    await session.commit()
    return response


@router.post("/listings/{listing_id}/suspend", response_model=OwnListingResponse)
async def suspend(listing_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                  session: AsyncSession = Depends(get_db_session)) -> OwnListingResponse:
    return await _listing_action(session, "suspend_listing", listing_id, moderator, payload.note, request)


@router.post("/listings/{listing_id}/restore", response_model=OwnListingResponse)
async def restore(listing_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                  session: AsyncSession = Depends(get_db_session)) -> OwnListingResponse:
    return await _listing_action(session, "restore_listing", listing_id, moderator, payload.note, request)


@router.post("/listings/{listing_id}/remove", response_model=OwnListingResponse)
async def remove(listing_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                 session: AsyncSession = Depends(get_db_session)) -> OwnListingResponse:
    return await _listing_action(session, "remove_listing", listing_id, moderator, payload.note, request)


@router.get("/listings/{listing_id}/history", response_model=list[ModerationEventResponse])
async def history(listing_id: IdPath, _m: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> list:
    return await MarketplaceModerationService(session).history(listing_id)


@router.get("/publishers", response_model=list[PublisherResponse])
async def publishers(offset: int = Query(default=0, ge=0, le=10_000), limit: int = Query(default=50, ge=1, le=100),
                     _m: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> list[PublisherResponse]:
    return [publisher_response(p) for p in await MarketplaceModerationService(session).list_publishers(limit, offset)]


@router.post("/publishers/{publisher_id}/suspend", response_model=PublisherResponse)
async def suspend_publisher(publisher_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                            session: AsyncSession = Depends(get_db_session)) -> PublisherResponse:
    p = await MarketplaceModerationService(session).set_publisher_suspended(publisher_id, moderator.id, True, payload.note, request=request)
    response = publisher_response(p)
    await session.commit()
    return response


@router.post("/publishers/{publisher_id}/restore", response_model=PublisherResponse)
async def restore_publisher(publisher_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                            session: AsyncSession = Depends(get_db_session)) -> PublisherResponse:
    p = await MarketplaceModerationService(session).set_publisher_suspended(publisher_id, moderator.id, False, payload.note, request=request)
    response = publisher_response(p)
    await session.commit()
    return response


@router.post("/publishers/{publisher_id}/verify", response_model=PublisherResponse)
async def verify_publisher(publisher_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                           session: AsyncSession = Depends(get_db_session)) -> PublisherResponse:
    p = await MarketplaceModerationService(session).set_verified(publisher_id, moderator.id, True, payload.note, request=request)
    response = publisher_response(p)
    await session.commit()
    return response


@router.post("/publishers/{publisher_id}/unverify", response_model=PublisherResponse)
async def unverify_publisher(publisher_id: IdPath, payload: ModerationAction, request: Request, moderator: User = Moderator,
                             session: AsyncSession = Depends(get_db_session)) -> PublisherResponse:
    p = await MarketplaceModerationService(session).set_verified(publisher_id, moderator.id, False, payload.note, request=request)
    response = publisher_response(p)
    await session.commit()
    return response


@router.delete("/reviews/{review_id}", status_code=204)
async def delete_review(review_id: IdPath, _m: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> None:
    await MarketplaceDiscoveryService(session).delete_review_as_moderator(review_id)
    await session.commit()


@router.get("/reviews/reported", response_model=list[ReportedReviewResponse])
async def reported_reviews(offset: int = Query(default=0, ge=0, le=10_000), limit: int = Query(default=50, ge=1, le=100),
                           _m: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> list:
    rows = await MarketplaceDiscoveryService(session).reported_reviews(offset, limit)
    return [ReportedReviewResponse(
        id=r.id, listing_id=r.listing_id, rating=r.rating, body=r.body, reviewer=name,
        created_at=r.created_at, updated_at=r.updated_at, hidden=r.hidden,
        report_count=r.report_count, reasons=reasons,
    ) for r, name, reasons in rows]


@router.post("/reviews/{review_id}/restore", status_code=204)
async def restore_review(review_id: IdPath, _m: User = Moderator, session: AsyncSession = Depends(get_db_session)) -> None:
    """Clears reports on a review judged acceptable and makes it visible again."""
    await MarketplaceDiscoveryService(session).restore_review(review_id)
    await session.commit()
