"""Developer publishing: publisher profile, listings, versions, release
control and analytics. JWT-only (not part of the API-key surface)."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.marketplace import (
    ListingCreate,
    ListingUpdate,
    ModerationEventResponse,
    OwnListingResponse,
    PublisherAnalytics,
    PublisherCreate,
    PublisherResponse,
    PublisherUpdate,
    RollbackRequest,
    VersionCreate,
    VersionDetail,
    VersionResponse,
    VersionUpdate,
    ModerationAction,
)
from app.services.marketplace_publish_service import MarketplacePublishService

router = APIRouter(prefix="/api/v1/publisher", tags=["publisher"])
_settings = get_settings()
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def own_listing(l) -> OwnListingResponse:
    return OwnListingResponse(
        id=l.id, slug=l.slug, kind=l.kind, name=l.name, summary=l.summary, description=l.description,
        category=l.category, tags=list(l.tags), pricing_model=l.pricing_model, price_cents=l.price_cents,
        currency=l.currency, billing_interval=l.billing_interval, trial_days=l.trial_days,
        status=l.status, visibility=l.visibility, published_version_id=l.published_version_id,
        install_count=l.install_count,
        rating_average=round(l.rating_sum / l.rating_count, 2) if l.rating_count else None,
        rating_count=l.rating_count, created_at=l.created_at, updated_at=l.updated_at,
    )


def publisher_response(p) -> PublisherResponse:
    return PublisherResponse(
        id=p.id, slug=p.slug, display_name=p.display_name, website=p.website, bio=p.bio,
        verified=p.verified, suspended=p.suspended, created_at=p.created_at,
    )


def version_detail(v) -> VersionDetail:
    return VersionDetail(
        id=v.id, listing_id=v.listing_id, version=v.version, status=v.status, changelog=v.changelog,
        capabilities=list(v.capabilities), risk_level=v.risk_level, min_platform_version=v.min_platform_version,
        review_note=v.review_note, submitted_at=v.submitted_at, created_at=v.created_at,
        content=v.content, content_hash=v.content_hash,
    )


@router.post("", response_model=PublisherResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: PublisherCreate, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublisherResponse:
    publisher = await MarketplacePublishService(session).register_publisher(
        current_user.id, slug=payload.slug, display_name=payload.display_name, website=payload.website,
        bio=payload.bio,
    )
    response = publisher_response(publisher)
    await session.commit()
    return response


@router.get("/me", response_model=PublisherResponse)
async def me(current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> PublisherResponse:
    return publisher_response(await MarketplacePublishService(session).get_publisher(current_user.id))


@router.patch("/me", response_model=PublisherResponse)
async def update_me(
    payload: PublisherUpdate, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublisherResponse:
    publisher = await MarketplacePublishService(session).update_publisher(
        current_user.id, payload.model_dump(exclude_none=True)
    )
    response = publisher_response(publisher)
    await session.commit()
    return response


@router.get("/analytics", response_model=PublisherAnalytics)
async def analytics(current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> dict:
    return await MarketplacePublishService(session).analytics(current_user.id)


@router.post("/listings", response_model=OwnListingResponse, status_code=status.HTTP_201_CREATED)
async def create_listing(
    payload: ListingCreate, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("publisher_write", _settings.rate_limit_project_create_per_minute)),
) -> OwnListingResponse:
    listing = await MarketplacePublishService(session).create_listing(current_user.id, payload.model_dump())
    await session.refresh(listing)
    response = own_listing(listing)
    await session.commit()
    return response


@router.get("/listings", response_model=list[OwnListingResponse])
async def list_listings(
    offset: int = Query(default=0, ge=0, le=10_000), limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[OwnListingResponse]:
    return [own_listing(l) for l in await MarketplacePublishService(session).list_listings(current_user.id, offset=offset, limit=limit)]


@router.get("/listings/{listing_id}", response_model=OwnListingResponse)
async def get_listing(listing_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> OwnListingResponse:
    return own_listing(await MarketplacePublishService(session).get_listing(listing_id, current_user.id))


@router.patch("/listings/{listing_id}", response_model=OwnListingResponse)
async def update_listing(
    listing_id: IdPath, payload: ListingUpdate, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> OwnListingResponse:
    listing = await MarketplacePublishService(session).update_listing(
        listing_id, current_user.id, payload.model_dump(exclude_unset=True)
    )
    response = own_listing(listing)
    await session.commit()
    return response


@router.delete("/listings/{listing_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_listing(listing_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> None:
    await MarketplacePublishService(session).delete_listing(listing_id, current_user.id)
    await session.commit()


@router.get("/listings/{listing_id}/history", response_model=list[ModerationEventResponse])
async def listing_history(listing_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> list:
    return await MarketplacePublishService(session).history(listing_id, current_user.id)


# --- versions -------------------------------------------------------------------


@router.get("/listings/{listing_id}/versions", response_model=list[VersionResponse])
async def list_versions(listing_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> list:
    return await MarketplacePublishService(session).list_versions(listing_id, current_user.id)


@router.post("/listings/{listing_id}/versions", response_model=VersionDetail, status_code=status.HTTP_201_CREATED)
async def create_version(
    listing_id: IdPath, payload: VersionCreate, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("publisher_write", _settings.rate_limit_project_create_per_minute)),
) -> VersionDetail:
    version = await MarketplacePublishService(session).create_version(listing_id, current_user.id, payload.model_dump())
    response = version_detail(version)
    await session.commit()
    return response


@router.get("/listings/{listing_id}/versions/{version_id}", response_model=VersionDetail)
async def get_version(listing_id: IdPath, version_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> VersionDetail:
    return version_detail(await MarketplacePublishService(session).get_version(listing_id, version_id, current_user.id))


@router.patch("/listings/{listing_id}/versions/{version_id}", response_model=VersionDetail)
async def update_version(
    listing_id: IdPath, version_id: IdPath, payload: VersionUpdate,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> VersionDetail:
    version = await MarketplacePublishService(session).update_version(
        listing_id, version_id, current_user.id, payload.model_dump(exclude_unset=True)
    )
    response = version_detail(version)
    await session.commit()
    return response


@router.delete("/listings/{listing_id}/versions/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard_version(listing_id: IdPath, version_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> None:
    await MarketplacePublishService(session).discard_draft(listing_id, version_id, current_user.id)
    await session.commit()


@router.post("/listings/{listing_id}/versions/{version_id}/submit", response_model=VersionDetail)
async def submit_version(
    listing_id: IdPath, version_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> VersionDetail:
    version = await MarketplacePublishService(session).submit_version(listing_id, version_id, current_user.id, request=request)
    response = version_detail(version)
    await session.commit()
    return response


@router.post("/listings/{listing_id}/versions/{version_id}/yank", response_model=VersionDetail)
async def yank_version(
    listing_id: IdPath, version_id: IdPath, payload: ModerationAction, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> VersionDetail:
    version = await MarketplacePublishService(session).yank_version(
        listing_id, version_id, current_user.id, payload.note, request=request
    )
    response = version_detail(version)
    await session.commit()
    return response


@router.post("/listings/{listing_id}/rollback", response_model=OwnListingResponse)
async def rollback(
    listing_id: IdPath, payload: RollbackRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OwnListingResponse:
    listing = await MarketplacePublishService(session).rollback(listing_id, current_user.id, payload.version_id, request=request)
    response = own_listing(listing)
    await session.commit()
    return response
