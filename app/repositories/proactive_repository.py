from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.notifications.models import Notification
from app.domain.proactive.models import (
    GoalEvent, HeldNotification, Monitor, MonitorCheck, NotificationPreference, ProactiveGoal,
)
from app.domain.workflows.models import WorkflowRun

TERMINAL_RUN = ("completed", "failed", "cancelled")


class ProactiveRepository:
    """Every user-facing read is scoped to ``owner_id``."""

    def __init__(self, session: AsyncSession):
        self._s = session

    # -- monitors
    async def add(self, obj):
        self._s.add(obj)
        await self._s.flush()
        return obj

    async def monitor(self, monitor_id: int, owner_id: int) -> Monitor | None:
        r = await self._s.execute(select(Monitor).where(Monitor.id == monitor_id, Monitor.owner_id == owner_id))
        return r.scalar_one_or_none()

    async def monitors(self, owner_id: int, before_id: int | None, limit: int) -> list[Monitor]:
        q = select(Monitor).where(Monitor.owner_id == owner_id, Monitor.status != "cancelled")
        if before_id:
            q = q.where(Monitor.id < before_id)
        return list((await self._s.execute(q.order_by(Monitor.id.desc()).limit(limit))).scalars())

    async def count_monitors(self, owner_id: int) -> int:
        r = await self._s.execute(
            select(func.count(Monitor.id)).where(Monitor.owner_id == owner_id, Monitor.status != "cancelled")
        )
        return int(r.scalar_one())

    async def lock_monitor(self, monitor_id: int) -> Monitor | None:
        r = await self._s.execute(
            select(Monitor).where(Monitor.id == monitor_id, Monitor.status == "active").with_for_update(skip_locked=True)
        )
        return r.scalar_one_or_none()

    async def lock_due_monitors(self, limit: int) -> list[Monitor]:
        r = await self._s.execute(
            select(Monitor)
            .where(Monitor.status == "active", Monitor.next_run_at <= func.now())
            .order_by(Monitor.next_run_at).limit(limit).with_for_update(skip_locked=True)
        )
        return list(r.scalars())

    async def checks(self, monitor_id: int, owner_id: int, before_id: int | None, limit: int) -> list[MonitorCheck]:
        q = select(MonitorCheck).where(MonitorCheck.monitor_id == monitor_id, MonitorCheck.owner_id == owner_id)
        if before_id:
            q = q.where(MonitorCheck.id < before_id)
        return list((await self._s.execute(q.order_by(MonitorCheck.id.desc()).limit(limit))).scalars())

    async def prune_checks(self, monitor_id: int, keep: int) -> None:
        cutoff = (await self._s.execute(
            select(MonitorCheck.id).where(MonitorCheck.monitor_id == monitor_id)
            .order_by(MonitorCheck.id.desc()).offset(keep).limit(1)
        )).scalar_one_or_none()
        if cutoff:
            await self._s.execute(
                delete(MonitorCheck).where(MonitorCheck.monitor_id == monitor_id, MonitorCheck.id <= cutoff)
            )

    # -- goals
    async def goal(self, goal_id: int, owner_id: int) -> ProactiveGoal | None:
        r = await self._s.execute(
            select(ProactiveGoal).where(ProactiveGoal.id == goal_id, ProactiveGoal.owner_id == owner_id)
        )
        return r.scalar_one_or_none()

    async def goals(self, owner_id: int, *, only_open: bool, before_id: int | None = None, limit: int = 100) -> list[ProactiveGoal]:
        q = select(ProactiveGoal).where(ProactiveGoal.owner_id == owner_id)
        q = q.where(ProactiveGoal.status.in_(("active", "paused"))) if only_open else q.where(ProactiveGoal.status != "cancelled")
        if before_id:
            q = q.where(ProactiveGoal.id < before_id)
        return list((await self._s.execute(q.order_by(ProactiveGoal.id.desc()).limit(limit))).scalars())

    async def count_goals(self, owner_id: int) -> int:
        r = await self._s.execute(
            select(func.count(ProactiveGoal.id)).where(
                ProactiveGoal.owner_id == owner_id, ProactiveGoal.status.in_(("active", "paused"))
            )
        )
        return int(r.scalar_one())

    async def lock_due_goals(self, limit: int) -> list[ProactiveGoal]:
        r = await self._s.execute(
            select(ProactiveGoal)
            .where(ProactiveGoal.status == "active", ProactiveGoal.next_run_at.is_not(None), ProactiveGoal.next_run_at <= func.now())
            .order_by(ProactiveGoal.next_run_at).limit(limit).with_for_update(skip_locked=True)
        )
        return list(r.scalars())

    async def goals_with_unsynced_runs(self, limit: int) -> list[tuple[ProactiveGoal, str]]:
        r = await self._s.execute(
            select(ProactiveGoal, WorkflowRun.status)
            .join(WorkflowRun, WorkflowRun.id == ProactiveGoal.last_run_id)
            .where(ProactiveGoal.last_run_synced.is_(False), WorkflowRun.status.in_(TERMINAL_RUN))
            .limit(limit).with_for_update(of=ProactiveGoal, skip_locked=True)
        )
        return [(g, s) for g, s in r.all()]

    async def live_run_exists(self, run_id: int | None) -> bool:
        if run_id is None:
            return False
        r = await self._s.execute(select(WorkflowRun.status).where(WorkflowRun.id == run_id))
        status = r.scalar_one_or_none()
        return status is not None and status not in TERMINAL_RUN

    async def goal_events(self, goal_id: int, owner_id: int, before_id: int | None, limit: int) -> list[GoalEvent]:
        q = select(GoalEvent).where(GoalEvent.goal_id == goal_id, GoalEvent.owner_id == owner_id)
        if before_id:
            q = q.where(GoalEvent.id < before_id)
        return list((await self._s.execute(q.order_by(GoalEvent.id.desc()).limit(limit))).scalars())

    async def unread_alerts_by_goal(self, owner_id: int) -> dict[int, int]:
        """Unread monitor notifications grouped by the goal their monitor serves."""
        r = await self._s.execute(
            select(Monitor.goal_id, func.count(Notification.id))
            .join(Notification, (Notification.resource_type == "monitor") & (Notification.resource_id == Monitor.id))
            .where(Monitor.owner_id == owner_id, Monitor.goal_id.is_not(None),
                   Notification.user_id == owner_id, Notification.read_at.is_(None))
            .group_by(Monitor.goal_id)
        )
        return {gid: n for gid, n in r.all()}

    # -- preferences & held notifications
    async def prefs(self, user_id: int) -> NotificationPreference | None:
        return await self._s.get(NotificationPreference, user_id)

    async def sent_since(self, user_id: int, since: datetime) -> int:
        r = await self._s.execute(
            select(func.count(Notification.id)).where(
                Notification.user_id == user_id, Notification.created_at >= since,
                Notification.kind.like("monitor.%") | Notification.kind.like("goal.%"),
            )
        )
        return int(r.scalar_one())

    async def due_held(self, limit: int) -> list[HeldNotification]:
        r = await self._s.execute(
            select(HeldNotification).where(HeldNotification.release_at <= func.now())
            .order_by(HeldNotification.release_at).limit(limit).with_for_update(skip_locked=True)
        )
        return list(r.scalars())
