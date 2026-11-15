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
    """Master Spec Sec. 44/47: success rate, latency, retry rate,
    model usage, agent usage -- aggregated from real execution data,
    not simulated.

    Requires authentication (any valid user) since no RBAC/admin role
    exists in this platform yet -- there is nothing to scope "admin
    only" against. Documented as a known limitation, not silently
    left fully open.
    """
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours)
    summary = await ExecutionMetricsRepository(session).get_summary(since=since)
    return {"since_hours": since_hours, **summary}
