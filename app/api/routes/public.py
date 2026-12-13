"""Unauthenticated endpoints for the public website and product demo.

* ``GET /api/v1/public/config``: what the marketing site and login page
  need to know (registration policy, maintenance, announcement, feature
  flags). Contains no secrets and no operational detail.
* ``POST /api/v1/public/contact``: contact/support/feedback inbox, read by
  super administrators. Rate limited per IP; a honeypot field discards
  naive bots without telling them.
* ``/api/v1/demo/*``: the isolated public demo (app/demo/fixtures.py).
  No database access, no provider, tool or network calls; rate limited
  per IP and gated by the ``public_demo`` feature flag.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.features import feature_gate
from app.api.dependencies.rate_limit import rate_limiter
from app.database.session import get_db_session
from app.demo.fixtures import DEMO_WORKSPACE, demo_reply
from app.domain.platform.models import ContactMessage
from app.schemas.public import ContactRequest, DemoChatRequest, PublicConfigResponse
from app.services.audit_service import AuditService
from app.services.content_service import ContentService
from app.services.platform_settings_service import get_settings_document

router = APIRouter(prefix="/api/v1/public", tags=["public"])
demo_router = APIRouter(
    prefix="/api/v1/demo", tags=["demo"], dependencies=[Depends(feature_gate("public_demo"))]
)


@router.get("/config", response_model=PublicConfigResponse)
async def public_config(
    _rate_limit: None = Depends(rate_limiter("public_config", 120)),
) -> PublicConfigResponse:
    doc = await get_settings_document()
    announcement = doc.announcement
    return PublicConfigResponse(
        registration_mode=doc.registration.mode,
        registration_message=doc.registration.message,
        maintenance=doc.maintenance.enabled,
        maintenance_message=doc.maintenance.message,
        announcement=(
            {"level": announcement.level, "message": announcement.message, "audience": announcement.audience}
            if announcement.enabled and announcement.message
            else None
        ),
        features=doc.feature_flags.model_dump(),
    )


@router.get("/plans")
async def public_plans(
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("public_plans", 60)),
) -> list[dict]:
    """Active plans for the public pricing page: the same rows and price
    logic as the authenticated /api/v1/billing/plans, minus internals
    (provider price ids are never exposed)."""
    from app.api.routes.billing import _plan_response
    from app.repositories.billing_repository import BillingRepository

    return [
        _plan_response(p).model_dump(exclude={"id"})
        for p in await BillingRepository(session).list_plans()
    ]


@router.get("/content/{kind}")
async def published_content(
    kind: Literal["docs", "changelog"],
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("public_content", 120)),
) -> list[dict]:
    """Published documentation pages / changelog entries (titles only)."""
    return await ContentService(session).published(kind)


@router.get("/content/{kind}/{slug}")
async def published_content_page(
    kind: Literal["docs", "changelog"],
    slug: str = Path(min_length=1, max_length=80, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$"),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("public_content", 120)),
) -> dict:
    """One published page: the pinned revision, never the draft."""
    return await ContentService(session).published_one(kind, slug)


@router.post("/contact", status_code=202)
async def submit_contact(
    payload: ContactRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("public_contact", 3)),
) -> dict:
    if payload.website:  # honeypot filled: accept silently, store nothing
        return {"status": "received"}
    message = ContactMessage(
        kind=payload.kind, name=payload.name.strip(), email=payload.email.strip().lower(),
        subject=payload.subject.strip(), message=payload.message.strip(),
    )
    session.add(message)
    await session.flush()
    # The audit row records that a message arrived, never its content.
    await AuditService(session).record(
        "public.contact.received", resource_type="contact_message", resource_id=message.id,
        details={"kind": payload.kind}, request=request,
    )
    await session.commit()
    return {"status": "received"}


@demo_router.get("/workspace")
async def demo_workspace(_rate_limit: None = Depends(rate_limiter("demo_read", 60))) -> dict:
    return DEMO_WORKSPACE


@demo_router.post("/chat")
async def demo_chat(
    payload: DemoChatRequest,
    _rate_limit: None = Depends(rate_limiter("demo_chat", 10)),
) -> dict:
    return demo_reply(payload.agent, payload.message)
