from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.usage_repository import UsageRepository
from app.schemas.admin import QuotaStatusResponse
from app.schemas.usage import UsageRecordResponse, UsageSummary
from app.services.quota_service import QuotaService
from app.services.usage_service import UsageService

router = APIRouter(prefix="/api/v1/usage", tags=["usage"])
_settings = get_settings()


def _service(session: AsyncSession) -> UsageService:
    return UsageService(session)


@router.get("", response_model=list[UsageRecordResponse])
async def list_usage(
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[UsageRecordResponse]:
    """List usage records for the current user, newest first."""
    service = _service(session)
    records = await service.get_recent_usage(
        user_id=current_user.id, before_id=before_id, limit=limit
    )
    return [UsageRecordResponse.model_validate(r) for r in records]


@router.get("/summary", response_model=UsageSummary)
async def get_usage_summary(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UsageSummary:
    """Get usage summary for the current user."""
    service = _service(session)
    return await service.get_summary(user_id=current_user.id)


@router.get("/quota", response_model=QuotaStatusResponse)
async def get_quota(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> QuotaStatusResponse:
    """The caller's usage limits and how much of each is consumed in the
    current window. Limits are changed by an administrator only."""
    from app.api.routes.admin import quota_status_response

    return quota_status_response(await QuotaService(session).get_status(current_user.id))


# There is deliberately no client-facing write endpoint. usage_records is
# trusted accounting data: token counts come from the provider response and
# cost from server-side pricing, and the only writer is the worker
# (app/workers/tasks.py) after an execution completes. A client-supplied
# record would let any account rewrite its own usage history.
