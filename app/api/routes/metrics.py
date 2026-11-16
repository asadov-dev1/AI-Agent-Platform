from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.execution_metrics_repository import ExecutionMetricsRepository

router = APIRouter(prefix="/api/v1/metrics", tags=["metrics"])


@router.get("/summary")
async def get_metrics_summary(
    since_hours: int = Query(default=24, ge=1, le=24 * 30),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Success rate, latency, retry rate, model usage and agent usage,
    aggregated from real execution data -- for the CALLER's executions
    only.

    Platform-wide figures expose other users' activity (volumes, models,
    failure rates), so they live behind the admin:metrics:read permission
    at GET /api/v1/admin/metrics/summary.
    """
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours)
    summary = await ExecutionMetricsRepository(session).get_summary(
        since=since, user_id=current_user.id
    )
    return {"since_hours": since_hours, "scope": "user", **summary}
