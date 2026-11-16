from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.execution_metric_model import ExecutionMetric
from app.domain.conversations.models import Execution


class ExecutionMetricsRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def record(
        self,
        message_id: int,
        status: str,
        latency_ms: int,
        retry_count: int,
        model: str | None,
        agent_id: str | None,
    ) -> None:
        """Upserts on message_id -- a Celery redelivery reaching the
        terminal-write point twice (extremely unlikely given the
        pending-status guard on complete_pending/fail_pending, but not
        impossible under a specific race) must not violate the unique
        constraint or raise; ON CONFLICT DO NOTHING keeps this
        write-only-once semantics without adding a second guard
        clause the caller would have to remember to check.
        """
        stmt = (
            pg_insert(ExecutionMetric)
            .values(
                message_id=message_id,
                status=status,
                latency_ms=latency_ms,
                retry_count=retry_count,
                model=model,
                agent_id=agent_id,
            )
            .on_conflict_do_nothing(index_elements=["message_id"])
        )
        await self._session.execute(stmt)

    async def get_summary(
        self, since: datetime | None = None, user_id: int | None = None
    ) -> dict:
        """Real, queryable aggregation over the execution data already
        collected -- success rate, average latency, average retries,
        and breakdowns by model/agent. Plain SQL, no metrics-server
        dependency."""
        base_filter = [ExecutionMetric.created_at >= since] if since else []
        if user_id is not None:
            # Scope to one user's executions. execution id == message id,
            # and executions carries the owning user (indexed user_id, id).
            base_filter.append(
                ExecutionMetric.message_id.in_(
                    select(Execution.id).where(Execution.user_id == user_id)
                )
            )

        totals_result = await self._session.execute(
            select(
                func.count(ExecutionMetric.id),
                func.count(ExecutionMetric.id).filter(ExecutionMetric.status == "completed"),
                func.count(ExecutionMetric.id).filter(ExecutionMetric.status == "failed"),
                func.avg(ExecutionMetric.latency_ms),
                func.avg(ExecutionMetric.retry_count),
            ).where(*base_filter)
        )
        total, completed, failed, avg_latency, avg_retries = totals_result.one()

        by_model_result = await self._session.execute(
            select(ExecutionMetric.model, func.count(ExecutionMetric.id))
            .where(*base_filter)
            .group_by(ExecutionMetric.model)
        )
        by_agent_result = await self._session.execute(
            select(ExecutionMetric.agent_id, func.count(ExecutionMetric.id))
            .where(*base_filter)
            .group_by(ExecutionMetric.agent_id)
        )

        return {
            "total_count": total or 0,
            "completed_count": completed or 0,
            "failed_count": failed or 0,
            "success_rate": (completed / total) if total else None,
            "avg_latency_ms": float(avg_latency) if avg_latency is not None else None,
            "avg_retry_count": float(avg_retries) if avg_retries is not None else None,
            "by_model": {model or "unknown": count for model, count in by_model_result.all()},
            "by_agent": {agent or "unknown": count for agent, count in by_agent_result.all()},
        }
