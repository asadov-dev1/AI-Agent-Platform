"""Administration API. Every route requires an explicit platform
permission (app/core/permissions.py); a denial is audited."""
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_permission
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.audit_repository import AuditLogRepository
from app.repositories.execution_metrics_repository import ExecutionMetricsRepository
from app.repositories.quota_repository import QuotaRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin import (
    AdminUserResponse,
    AdminUserUpdateRequest,
    AuditLogResponse,
    QuotaStatusResponse,
    QuotaUpdateRequest,
)
from app.services.admin_service import AdminService
from app.services.audit_service import AuditService
from app.services.quota_service import QuotaService, QuotaStatus

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

UserIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def quota_status_response(status: QuotaStatus) -> QuotaStatusResponse:
    return QuotaStatusResponse(
        monthly_token_limit=status.monthly_token_limit,
        monthly_tokens_used=status.monthly_tokens_used,
        monthly_cost_limit_usd=f"{status.monthly_cost_limit_usd:.6f}",
        monthly_cost_used_usd=f"{status.monthly_cost_used_usd:.6f}",
        daily_message_limit=status.daily_message_limit,
        daily_messages_used=status.daily_messages_used,
        month_started_at=status.month_started_at,
        day_started_at=status.day_started_at,
        has_override=status.has_override,
        exceeded=status.exceeded(),
    )


@router.get("/overview")
async def system_overview(
    _admin: User = Depends(require_permission(Permission.admin_system_read)),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    return await AdminService(session).system_overview()


@router.get("/metrics/summary")
async def platform_metrics_summary(
    since_hours: int = Query(default=24, ge=1, le=24 * 30),
    _admin: User = Depends(require_permission(Permission.admin_metrics_read)),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Execution metrics across ALL users."""
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours)
    summary = await ExecutionMetricsRepository(session).get_summary(since=since)
    return {"since_hours": since_hours, "scope": "platform", **summary}


@router.get("/users", response_model=list[AdminUserResponse])
async def list_users(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1, max_length=64),
    _admin: User = Depends(require_permission(Permission.admin_users_read)),
    session: AsyncSession = Depends(get_db_session),
) -> list[AdminUserResponse]:
    users = await UserRepository(session).list_page(
        before_id=before_id, limit=limit, search=search
    )
    return [AdminUserResponse.model_validate(u) for u in users]


@router.patch("/users/{user_id}", response_model=AdminUserResponse)
async def update_user(
    user_id: UserIdPath,
    payload: AdminUserUpdateRequest,
    request: Request,
    admin: User = Depends(require_permission(Permission.admin_users_write)),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserResponse:
    user = await AdminService(session).update_user(
        admin, user_id, role=payload.role, is_active=payload.is_active, request=request
    )
    response = AdminUserResponse.model_validate(user)
    await session.commit()
    return response


@router.get("/users/{user_id}/quota", response_model=QuotaStatusResponse)
async def get_user_quota(
    user_id: UserIdPath,
    _admin: User = Depends(require_permission(Permission.admin_users_read)),
    session: AsyncSession = Depends(get_db_session),
) -> QuotaStatusResponse:
    await AdminService(session).get_user(user_id)
    return quota_status_response(await QuotaService(session).get_status(user_id))


@router.put("/users/{user_id}/quota", response_model=QuotaStatusResponse)
async def set_user_quota(
    user_id: UserIdPath,
    payload: QuotaUpdateRequest,
    request: Request,
    admin: User = Depends(require_permission(Permission.admin_quotas_write)),
    session: AsyncSession = Depends(get_db_session),
) -> QuotaStatusResponse:
    """Replaces the user's quota override. A null field inherits the
    platform default; all-null removes the override entirely."""
    await AdminService(session).get_user(user_id)
    limits = payload.model_dump()
    repo = QuotaRepository(session)
    if all(value is None for value in limits.values()):
        await repo.delete(user_id)
    else:
        await repo.upsert(user_id, updated_by=admin.id, **limits)
    await AuditService(session).record(
        "admin.quota.update",
        actor_user_id=admin.id,
        resource_type="user",
        resource_id=user_id,
        details={k: (None if v is None else str(v)) for k, v in limits.items()},
        request=request,
    )
    response = quota_status_response(await QuotaService(session).get_status(user_id))
    await session.commit()
    return response


@router.get("/audit-logs", response_model=list[AuditLogResponse])
async def list_audit_logs(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=200),
    actor_user_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    action: str | None = Query(default=None, min_length=1, max_length=64),
    outcome: str | None = Query(default=None, pattern="^(success|failure|denied)$"),
    since_hours: int | None = Query(default=None, ge=1, le=24 * 365),
    _admin: User = Depends(require_permission(Permission.admin_audit_read)),
    session: AsyncSession = Depends(get_db_session),
) -> list[AuditLogResponse]:
    since = (
        datetime.now(timezone.utc) - timedelta(hours=since_hours) if since_hours else None
    )
    entries = await AuditLogRepository(session).list_page(
        before_id=before_id,
        limit=limit,
        actor_user_id=actor_user_id,
        action=action,
        outcome=outcome,
        since=since,
    )
    return [AuditLogResponse.model_validate(e) for e in entries]
