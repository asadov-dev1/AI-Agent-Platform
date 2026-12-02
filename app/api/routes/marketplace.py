"""Marketplace discovery, installs and reviews (any authenticated user).

The legacy custom-agent marketplace stays in agents.py; this router is
the generic listing/version/install layer. Paths live under
/api/v1/marketplace, so API keys reach them through the existing
``agents`` scope."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.marketplace.manifest import is_compatible, public_agent_content
from app.schemas.marketplace import (
    CategoryCount,
    InstallRequest,
    InstallResponse,
    InstallUpdateRequest,
    InstallUpgradeRequest,
    ToolInvokeRequest,
    ToolInvokeResponse,
    ListingDetail,
    ListingResponse,
    PublisherProfile,
    ReviewReportRequest,
    ReviewRequest,
    ReviewResponse,
)
from app.services.marketplace_discovery_service import MarketplaceDiscoveryService
from app.services.marketplace_install_service import MarketplaceInstallService
from app.services.marketplace_tool_service import MarketplaceToolService

router = APIRouter(prefix="/api/v1/marketplace", tags=["marketplace"])
_settings = get_settings()
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def listing_view(listing, publisher, version, installed: bool = False, entitled: bool | None = None) -> dict:
    return {
        "id": listing.id, "slug": listing.slug, "kind": listing.kind, "name": listing.name,
        "summary": listing.summary, "description": listing.description, "category": listing.category,
        "tags": list(listing.tags), "pricing_model": listing.pricing_model,
        "price_cents": listing.price_cents, "currency": listing.currency,
        "billing_interval": listing.billing_interval, "trial_days": listing.trial_days,
        "entitled": listing.pricing_model == "free" if entitled is None else entitled,
        "publisher": {"slug": publisher.slug, "display_name": publisher.display_name, "verified": publisher.verified},
        "version": version.version, "capabilities": list(version.capabilities),
        "risk_level": version.risk_level, "compatible": is_compatible(version.min_platform_version),
        "install_count": listing.install_count,
        "rating_average": round(listing.rating_sum / listing.rating_count, 2) if listing.rating_count else None,
        "rating_count": listing.rating_count, "installed": installed,
        "visibility": listing.visibility,
    }


def public_content(listing, version, viewer_id: int, publisher) -> dict:
    """Package content as shown to a browser/installer: agent prompts stay
    private to their publisher unless published openly."""
    if listing.kind == "agent" and publisher.user_id != viewer_id:
        return public_agent_content(version.content)
    return version.content


async def _detail(service: MarketplaceDiscoveryService, listing, publisher, version, user_id: int) -> dict:
    from app.services.marketplace_entitlement_service import MarketplaceEntitlementService

    installed = await service.installed_listing_ids(user_id, [listing.id])
    entitled = await MarketplaceEntitlementService(service._session).has_access(user_id, listing, publisher.user_id)
    return {
        **listing_view(listing, publisher, version, listing.id in installed, entitled),
        "content": public_content(listing, version, user_id, publisher), "changelog": version.changelog,
        "versions": await service.approved_versions(listing.id),
        "run_count_30d": await service.run_count(listing.id),
        "created_at": listing.created_at, "updated_at": listing.updated_at,
    }


@router.get("/listings", response_model=list[ListingResponse])
async def search_listings(
    q: str | None = Query(default=None, min_length=1, max_length=80),
    kind: Literal["agent", "tool", "workflow_template", "integration"] | None = None,
    category: str | None = Query(default=None, max_length=40),
    tag: str | None = Query(default=None, max_length=24),
    verified_only: bool = False,
    pricing: Literal["free", "paid", "subscription"] | None = None,
    min_rating: float | None = Query(default=None, ge=1, le=5),
    sort: Literal["popular", "rating", "newest"] = "popular",
    offset: int = Query(default=0, ge=0, le=10_000),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    service = MarketplaceDiscoveryService(session)
    rows = await service.search(
        q=q, kind=kind, category=category, tag=tag, verified_only=verified_only, pricing=pricing,
        min_rating=min_rating, sort=sort, offset=offset, limit=limit,
    )
    installed = await service.installed_listing_ids(current_user.id, [l.id for l, _, _ in rows])
    return [listing_view(l, p, v, l.id in installed) for l, p, v in rows]


@router.get("/categories", response_model=list[CategoryCount])
async def list_categories(
    _user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[CategoryCount]:
    return [CategoryCount(category=c, count=n) for c, n in await MarketplaceDiscoveryService(session).categories()]


@router.get("/listings/{listing_id}", response_model=ListingDetail)
async def get_listing(
    listing_id: IdPath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    service = MarketplaceDiscoveryService(session)
    listing, publisher, version = await service.get(listing_id, current_user.id)
    return await _detail(service, listing, publisher, version, current_user.id)


@router.get("/listings/by-slug/{slug}", response_model=ListingDetail)
async def get_listing_by_slug(
    slug: Annotated[str, Path(min_length=3, max_length=64, pattern=r"^[a-z0-9-]+$")],
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> dict:
    """The shareable link form; the only way to reach an unlisted listing."""
    service = MarketplaceDiscoveryService(session)
    listing, publisher, version = await service.get_by_slug(slug, current_user.id)
    return await _detail(service, listing, publisher, version, current_user.id)


@router.get("/publishers/{slug}", response_model=PublisherProfile)
async def publisher_profile(
    slug: Annotated[str, Path(min_length=3, max_length=40, pattern=r"^[a-z0-9-]+$")],
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> dict:
    service = MarketplaceDiscoveryService(session)
    publisher, rows = await service.publisher_profile(slug)
    installed = await service.installed_listing_ids(current_user.id, [l.id for l, _, _ in rows])
    rating_sum = sum(l.rating_sum for l, _, _ in rows)
    rating_count = sum(l.rating_count for l, _, _ in rows)
    return {
        "slug": publisher.slug, "display_name": publisher.display_name, "website": publisher.website,
        "bio": publisher.bio, "verified": publisher.verified, "created_at": publisher.created_at,
        "listing_count": len(rows), "total_installs": sum(l.install_count for l, _, _ in rows),
        "rating_average": round(rating_sum / rating_count, 2) if rating_count else None,
        "rating_count": rating_count,
        "listings": [listing_view(l, p, v, l.id in installed) for l, p, v in rows],
    }


@router.get("/listings/{listing_id}/reviews", response_model=list[ReviewResponse])
async def list_reviews(
    listing_id: IdPath, offset: int = Query(default=0, ge=0, le=10_000), limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[ReviewResponse]:
    rows = await MarketplaceDiscoveryService(session).list_reviews(listing_id, current_user.id, offset, limit)
    return [_review(r, name, current_user.id) for r, name in rows]


def _review(review, username: str, viewer_id: int | None = None) -> ReviewResponse:
    return ReviewResponse(
        id=review.id, listing_id=review.listing_id, rating=review.rating, body=review.body,
        reviewer=username, created_at=review.created_at, updated_at=review.updated_at,
        own=viewer_id is not None and review.user_id == viewer_id,
    )


@router.post("/listings/{listing_id}/reviews/{review_id}/report", status_code=status.HTTP_204_NO_CONTENT)
async def report_review(
    listing_id: IdPath, review_id: IdPath, payload: ReviewReportRequest,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("marketplace_review_report", _settings.rate_limit_project_create_per_minute)),
) -> None:
    await MarketplaceDiscoveryService(session).report_review(listing_id, review_id, current_user.id, payload.reason)
    await session.commit()


@router.put("/listings/{listing_id}/review", response_model=ReviewResponse)
async def put_review(
    listing_id: IdPath, payload: ReviewRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("marketplace_review", _settings.rate_limit_project_create_per_minute)),
) -> ReviewResponse:
    review, name = await MarketplaceDiscoveryService(session).upsert_review(
        listing_id, current_user.id, payload.rating, payload.body
    )
    response = _review(review, name, current_user.id)
    await session.commit()
    return response


@router.delete("/listings/{listing_id}/review", status_code=status.HTTP_204_NO_CONTENT)
async def remove_review(
    listing_id: IdPath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await MarketplaceDiscoveryService(session).delete_review(listing_id, current_user.id)
    await session.commit()


# --- installs -----------------------------------------------------------------


@router.post("/listings/{listing_id}/install", response_model=InstallResponse, status_code=status.HTTP_201_CREATED)
async def install_listing(
    listing_id: IdPath, payload: InstallRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("marketplace_install", _settings.rate_limit_project_create_per_minute)),
) -> dict:
    service = MarketplaceInstallService(session)
    install = await service.install(current_user.id, listing_id, payload.accept_capabilities, payload.config)
    view = (await service.views([install]))[0]
    await session.commit()
    return view


@router.get("/installs", response_model=list[InstallResponse])
async def list_installs(
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    service = MarketplaceInstallService(session)
    return await service.views(await service.list_installs(current_user.id))


@router.get("/installs/{install_id}", response_model=InstallResponse)
async def get_install(
    install_id: IdPath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    service = MarketplaceInstallService(session)
    return (await service.views([await service.get_owned(install_id, current_user.id)]))[0]


@router.patch("/installs/{install_id}", response_model=InstallResponse)
async def update_install(
    install_id: IdPath, payload: InstallUpdateRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    service = MarketplaceInstallService(session)
    if payload.config is not None:
        await service.set_config(install_id, current_user.id, payload.config)
    install = await service.get_owned(install_id, current_user.id)
    if payload.enabled is not None:
        install = await service.set_enabled(install_id, current_user.id, payload.enabled)
    view = (await service.views([install]))[0]
    await session.commit()
    return view


@router.post("/installs/{install_id}/update", response_model=InstallResponse)
async def upgrade_install(
    install_id: IdPath, payload: InstallUpgradeRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    service = MarketplaceInstallService(session)
    install = await service.upgrade(
        install_id, current_user.id, payload.accept_capabilities,
        target_version=payload.version, config=payload.config,
    )
    view = (await service.views([install]))[0]
    await session.commit()
    return view


@router.delete("/installs/{install_id}", status_code=status.HTTP_204_NO_CONTENT)
async def uninstall(
    install_id: IdPath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await MarketplaceInstallService(session).uninstall(install_id, current_user.id)
    await session.commit()


@router.post("/installs/{install_id}/invoke", response_model=ToolInvokeResponse, status_code=status.HTTP_202_ACCEPTED)
async def invoke_tool(
    install_id: IdPath, payload: ToolInvokeRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("sandbox_create", _settings.rate_limit_sandbox_create_per_minute)),
) -> dict:
    """Runs an installed tool package in the sandbox; poll
    ``GET /api/v1/sandbox/{sandbox_id}`` for the result."""
    sandbox = await MarketplaceToolService(session).invoke(
        install_id, current_user.id, payload.project_id, payload.input
    )
    await session.commit()
    return {"sandbox_id": sandbox.id, "status": sandbox.status}
