"""Webhook endpoint management and delivery history (interactive login
only, like key management -- see app/api/routes/developer.py)."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.webhook_events import EVENT_TYPES
from app.database.session import get_db_session
from app.domain.developer.models import WebhookEndpoint
from app.domain.users.models import User
from app.schemas.developer import (
    WebhookCreatedResponse, WebhookCreateRequest, WebhookDeliveryResponse, WebhookEventInfo,
    WebhookResponse, WebhookUpdateRequest,
)
from app.services.webhook_service import WebhookService

router = APIRouter(prefix="/api/v1/developer", tags=["developer"])

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
_manage = Depends(rate_limiter("webhook_manage", 30))


def _view(e: WebhookEndpoint) -> WebhookResponse:
    return WebhookResponse.model_validate(e)


@router.get("/webhook-events", response_model=list[WebhookEventInfo])
async def webhook_events(current_user: User = Depends(get_current_user)) -> list[WebhookEventInfo]:
    return [WebhookEventInfo(type=t, description=d) for t, d in EVENT_TYPES.items()]


@router.post(
    "/webhooks", response_model=WebhookCreatedResponse, status_code=status.HTTP_201_CREATED,
    dependencies=[_manage],
)
async def create_webhook(
    payload: WebhookCreateRequest, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookCreatedResponse:
    endpoint, secret = await WebhookService(session).create(
        current_user.id, url=payload.url, event_types=payload.event_types,
        description=payload.description, request=request,
    )
    await session.commit()
    return WebhookCreatedResponse(**_view(endpoint).model_dump(), secret=secret)


@router.get("/webhooks", response_model=list[WebhookResponse])
async def list_webhooks(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WebhookResponse]:
    return [_view(e) for e in await WebhookService(session).list(current_user.id)]


@router.patch("/webhooks/{endpoint_id}", response_model=WebhookResponse, dependencies=[_manage])
async def update_webhook(
    endpoint_id: IdPath, payload: WebhookUpdateRequest, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookResponse:
    endpoint = await WebhookService(session).update(
        current_user.id, endpoint_id, url=payload.url, event_types=payload.event_types,
        description=payload.description, is_active=payload.is_active, request=request,
    )
    await session.commit()
    return _view(endpoint)


@router.post("/webhooks/{endpoint_id}/rotate-secret", response_model=WebhookCreatedResponse, dependencies=[_manage])
async def rotate_webhook_secret(
    endpoint_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookCreatedResponse:
    endpoint, secret = await WebhookService(session).rotate_secret(current_user.id, endpoint_id, request)
    await session.commit()
    return WebhookCreatedResponse(**_view(endpoint).model_dump(), secret=secret)


@router.delete("/webhooks/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(
    endpoint_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    await WebhookService(session).delete(current_user.id, endpoint_id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/webhooks/{endpoint_id}/test", response_model=WebhookDeliveryResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[_manage],
)
async def test_webhook(
    endpoint_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookDeliveryResponse:
    """Queues a ``webhook.test`` event; it is delivered (and signed) like any other."""
    delivery = await WebhookService(session).send_test(current_user.id, endpoint_id)
    await session.commit()
    return WebhookDeliveryResponse.model_validate(delivery)


@router.get("/webhooks/{endpoint_id}/deliveries", response_model=list[WebhookDeliveryResponse])
async def list_deliveries(
    endpoint_id: IdPath,
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    delivery_status: Literal["pending", "succeeded", "failed"] | None = Query(default=None, alias="status"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WebhookDeliveryResponse]:
    rows = await WebhookService(session).list_deliveries(
        current_user.id, endpoint_id, before_id=before_id, limit=limit, status=delivery_status
    )
    return [WebhookDeliveryResponse.model_validate(r) for r in rows]


@router.post(
    "/webhooks/{endpoint_id}/deliveries/{delivery_id}/redeliver",
    response_model=WebhookDeliveryResponse, status_code=status.HTTP_202_ACCEPTED, dependencies=[_manage],
)
async def redeliver(
    endpoint_id: IdPath, delivery_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookDeliveryResponse:
    delivery = await WebhookService(session).redeliver(current_user.id, endpoint_id, delivery_id, request)
    await session.commit()
    return WebhookDeliveryResponse.model_validate(delivery)
