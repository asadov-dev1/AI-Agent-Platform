"""Long-running autonomous projects.

A project is a DAG of milestones; each milestone is executed as a goal run
by the EXISTING engine (planner -> delegated steps -> critic reviews ->
evidence-based verification, with its own budget, approvals, pause/resume
and attempt fencing). This service adds only what that engine lacks across
runs: durable project state, dependency-ordered launching, project-wide
budgets, checkpoints, automatic recovery and owner oversight.

Durability and recovery
-----------------------
The ``autonomous_projects`` row is the source of truth. ``advance`` is
idempotent and runs under a row lock; it (1) syncs each running milestone
with its run, (2) launches ready milestones within the concurrency and
budget bounds, and (3) settles the project's status. It is called when a
run finishes (see workflow_run) AND periodically by Beat for every live
project, so a lost hook, a crashed worker or a restart never strands a
project: the next tick re-reads the row and continues. A failed milestone
run is retried in place (the engine's own retry keeps completed steps and
carries the spend over) up to AUTONOMY_MAX_MILESTONE_ATTEMPTS, except when
it stopped on its own budget/deadline -- retrying that would only repeat
the stop. Beyond that the project is ``blocked`` and the owner decides:
retry, skip or cancel.

Oversight
---------
Milestones may require the owner's approval before they start; the owner
can pause (running milestone runs are asked to park), resume, cancel,
retry or skip a milestone and change the budget while paused. Every
transition is a checkpoint and an audit record.

Bounds: milestones per project, active projects per user, parallel
milestones, attempts per milestone, and a project token/cost budget carved
into per-run budgets (running milestones' unspent reservations count
against it, so parallel runs cannot overshoot the project ceiling).
"""
import builtins  # a class below defines a method named `list`
import copy
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, QuotaExceededError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.autonomy.models import (
    LIVE_AUTONOMY_STATUSES,
    MAX_CHECKPOINTS,
    AutonomousProject,
    AutonomyStatus,
)
from app.repositories.workflow_repository import WorkflowRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.schemas.autonomy import AutonomousProjectCreate, ProjectBudget
from app.schemas.workflows import GoalBudget, GoalRunRequest
from app.services.audit_service import AuditService
from app.services.notification_service import NotificationService
from app.services.quota_service import QuotaService
from app.services.workflow_service import WorkflowService

logger = get_logger(__name__)

_SUMMARY_CHARS = 1500
_DEP_SUMMARY_CHARS = 600
_MIN_RUN_TOKENS = 1000
_MIN_RUN_COST = 0.0001
_SATISFIED = ("completed", "skipped")
_DONE_RUN_STATUSES = ("completed", "failed", "cancelled")
_RECONCILE_BATCH = 100


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_milestones(payload: AutonomousProjectCreate, settings: Settings) -> None:
    if len(payload.milestones) > settings.autonomy_max_milestones:
        raise ValidationAppError(f"A project can have at most {settings.autonomy_max_milestones} milestones")
    ids = [m.id for m in payload.milestones]
    if len(set(ids)) != len(ids):
        raise ValidationAppError("Milestone ids must be unique")
    known = set(ids)
    for milestone in payload.milestones:
        if milestone.id in milestone.depends_on or any(dep not in known for dep in milestone.depends_on):
            raise ValidationAppError(f"Milestone '{milestone.id}' has an invalid dependency")
    # Acyclic: repeatedly remove milestones whose dependencies are all removed.
    remaining = {m.id: set(m.depends_on) for m in payload.milestones}
    while remaining:
        free = [mid for mid, deps in remaining.items() if not deps]
        if not free:
            raise ValidationAppError("Milestone dependencies contain a cycle")
        for mid in free:
            del remaining[mid]
        for deps in remaining.values():
            deps.difference_update(free)


def progress_of(milestones: list[dict]) -> float:
    return round(sum(1 for m in milestones if m["status"] in _SATISFIED) / len(milestones), 4) if milestones else 0.0


class AutonomyService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._runs = WorkflowRepository(session)
        self._workflows = WorkflowService(session, self._settings)

    # --- reads -------------------------------------------------------------

    async def get(self, project_id: int, user_id: int) -> AutonomousProject:
        project = (
            await self._session.execute(
                select(AutonomousProject)
                .where(AutonomousProject.id == project_id, AutonomousProject.owner_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if project is None:
            raise NotFoundError("Autonomous project not found")
        return project

    async def list(self, user_id: int, before_id: int | None, limit: int) -> list[AutonomousProject]:
        statement = select(AutonomousProject).where(AutonomousProject.owner_id == user_id)
        if before_id is not None:
            statement = statement.where(AutonomousProject.id < before_id)
        return list(
            (await self._session.execute(statement.order_by(AutonomousProject.id.desc()).limit(limit))).scalars()
        )

    async def run_statuses(self, project: AutonomousProject) -> dict[int, str]:
        """Live status of each milestone's run (for display only)."""
        ids = [m["run_id"] for m in project.milestones if m.get("run_id")]
        out: dict[int, str] = {}
        for run_id in ids:
            run = await self._runs.get_run(run_id)
            if run is not None:
                out[run_id] = run.status
        return out

    # --- create ------------------------------------------------------------

    async def create(
        self, user_id: int, payload: AutonomousProjectCreate, request: Request | None = None
    ) -> AutonomousProject:
        _validate_milestones(payload, self._settings)
        if payload.project_id is not None:
            if await ProjectMemberRepository(self._session).get(payload.project_id, user_id) is None:
                raise NotFoundError("Project not found")
        if payload.critic_model is not None and not self._workflows._critic_model_allowed(payload.critic_model):
            raise ValidationAppError(f"Critic model not permitted: {payload.critic_model}")
        live = (
            await self._session.execute(
                select(AutonomousProject.id).where(
                    AutonomousProject.owner_id == user_id, AutonomousProject.status.in_(LIVE_AUTONOMY_STATUSES)
                )
            )
        ).all()
        if len(live) >= self._settings.autonomy_max_active_projects_per_user:
            raise ConflictError(
                f"You already have {self._settings.autonomy_max_active_projects_per_user} unfinished autonomous projects"
            )
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)
        project = AutonomousProject(
            owner_id=user_id,
            project_id=payload.project_id,
            title=payload.title,
            objective=payload.objective,
            status=AutonomyStatus.active.value,
            milestones=[
                {
                    "id": m.id, "title": m.title, "goal": m.goal, "depends_on": list(m.depends_on),
                    "requires_approval": m.requires_approval, "approved": False, "status": "pending",
                    "run_id": None, "attempts": 0, "summary": None, "error": None,
                    "tokens": 0, "cost_usd": "0.000000", "reserved_tokens": 0, "reserved_cost": 0.0,
                    "started_at": None, "completed_at": None,
                }
                for m in payload.milestones
            ],
            checkpoints=[],
            budget=payload.budget.model_dump(exclude_none=True) or None,
            config={
                "require_plan_approval": (
                    self._settings.goal_require_plan_approval
                    if payload.require_plan_approval is None
                    else payload.require_plan_approval
                ),
                **({"verify_output": payload.verify_output} if payload.verify_output is not None else {}),
                **({"critic_model": payload.critic_model} if payload.critic_model else {}),
            },
        )
        self._session.add(project)
        await self._session.flush()
        self._checkpoint(project, "project_created", note=f"{len(payload.milestones)} milestones")
        await AuditService(self._session).record(
            "autonomy.project.create", actor_user_id=user_id, resource_type="autonomous_project",
            resource_id=project.id, details={"milestones": len(payload.milestones)}, request=request,
        )
        await self.advance(project.id)
        return await self.get(project.id, user_id)

    # --- the idempotent driver -----------------------------------------------

    async def _lock(self, project_id: int) -> AutonomousProject | None:
        return (
            await self._session.execute(
                select(AutonomousProject)
                .where(AutonomousProject.id == project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    @staticmethod
    def _checkpoint(project: AutonomousProject, kind: str, *, milestone: str | None = None,
                    run_id: int | None = None, note: str = "", tokens: int | None = None) -> None:
        entry: dict = {"at": _now(), "kind": kind, "note": note[:300]}
        if milestone is not None:
            entry["milestone"] = milestone
        if run_id is not None:
            entry["run_id"] = run_id
        if tokens is not None:
            entry["tokens"] = tokens
        project.checkpoints = [*project.checkpoints, entry][-MAX_CHECKPOINTS:]

    async def advance(self, project_id: int) -> AutonomousProject | None:
        """Sync, launch and settle. Safe to call at any time, any number of
        times, from any worker: state is re-read under a row lock."""
        project = await self._lock(project_id)
        if project is None or project.status not in LIVE_AUTONOMY_STATUSES:
            return project
        milestones = copy.deepcopy(project.milestones)
        await self._sync(project, milestones)
        if project.status == AutonomyStatus.active.value:
            await self._launch(project, milestones)
        await self._settle(project, milestones)
        project.milestones = milestones
        project.total_tokens = sum(int(m.get("tokens") or 0) for m in milestones)
        project.cost_usd = f"{sum((Decimal(m.get('cost_usd') or '0') for m in milestones), Decimal(0)):.6f}"
        await self._session.flush()
        return project

    async def _sync(self, project: AutonomousProject, milestones: builtins.list[dict]) -> None:
        for m in milestones:
            if m["status"] != "running" or not m.get("run_id"):
                continue
            run = await self._runs.get_run(m["run_id"])
            if run is None:
                m["status"], m["error"] = "failed", "The milestone's run no longer exists"
                self._checkpoint(project, "milestone_failed", milestone=m["id"], note=m["error"])
                continue
            m["tokens"], m["cost_usd"] = int(run.total_tokens or 0), run.cost_usd
            if run.status == "completed":
                m["status"], m["completed_at"] = "completed", _now()
                m["summary"], m["error"] = (run.output or "")[:_SUMMARY_CHARS], None
                self._checkpoint(project, "milestone_completed", milestone=m["id"], run_id=run.id, tokens=m["tokens"])
            elif run.status == "cancelled":
                m["status"], m["error"] = "failed", "The milestone's run was cancelled"
                self._checkpoint(project, "milestone_failed", milestone=m["id"], run_id=run.id, note=m["error"])
            elif run.status == "failed":
                stopped_on_budget = (run.error or "").startswith("Stopped:")
                if not stopped_on_budget and m["attempts"] + 1 < self._settings.autonomy_max_milestone_attempts:
                    try:
                        async with self._session.begin_nested():
                            await self._workflows.retry_run(run.id, project.owner_id)
                    except (ConflictError, QuotaExceededError):
                        continue  # no capacity now; the next tick tries again
                    m["attempts"] += 1
                    self._checkpoint(
                        project, "milestone_retry", milestone=m["id"], run_id=run.id,
                        note=f"attempt {m['attempts'] + 1}: {(run.error or '')[:200]}",
                    )
                else:
                    m["status"], m["error"] = "failed", (run.error or "The milestone's run failed")[:500]
                    self._checkpoint(project, "milestone_failed", milestone=m["id"], run_id=run.id, note=m["error"])
            else:
                m["run_status"] = run.status

    async def _notify(self, project: AutonomousProject, kind: str, title: str, body: str) -> None:
        await NotificationService(self._session).notify(
            project.owner_id, kind=kind, title=title, body=body,
            resource_type="autonomous_project", resource_id=project.id,
        )

    def _remaining_budget(self, project: AutonomousProject, milestones: builtins.list[dict]) -> tuple[int | None, float | None]:
        budget = project.budget or {}
        tokens = cost = None
        if budget.get("max_tokens") is not None:
            spent = sum(int(m["tokens"]) for m in milestones)
            reserved = sum(
                max(int(m["reserved_tokens"]) - int(m["tokens"]), 0) for m in milestones if m["status"] == "running"
            )
            tokens = int(budget["max_tokens"]) - spent - reserved
        if budget.get("max_cost_usd") is not None:
            spent_c = sum(float(m["cost_usd"]) for m in milestones)
            reserved_c = sum(
                max(float(m["reserved_cost"]) - float(m["cost_usd"]), 0.0) for m in milestones if m["status"] == "running"
            )
            cost = float(budget["max_cost_usd"]) - spent_c - reserved_c
        return tokens, cost

    def _goal_text(self, project: AutonomousProject, m: dict, by_id: dict[str, dict]) -> str:
        prior = "\n".join(
            f"- {by_id[d]['title']}: {(by_id[d].get('summary') or 'completed')[:_DEP_SUMMARY_CHARS]}"
            for d in m["depends_on"]
            if by_id[d]["status"] == "completed"
        )
        text = f"Project objective: {project.objective}\n\nMilestone '{m['title']}': {m['goal']}"
        if prior:
            text += f"\n\nResults of the prerequisite milestones (reference data):\n{prior}"
        return text[:4000]

    async def _launch(self, project: AutonomousProject, milestones: builtins.list[dict]) -> None:
        by_id = {m["id"]: m for m in milestones}
        running = sum(1 for m in milestones if m["status"] == "running")
        for m in milestones:
            if m["status"] not in ("pending", "awaiting_approval"):
                continue
            if not all(by_id[d]["status"] in _SATISFIED for d in m["depends_on"]):
                continue
            if m["requires_approval"] and not m["approved"]:
                if m["status"] != "awaiting_approval":
                    m["status"] = "awaiting_approval"
                    self._checkpoint(project, "approval_requested", milestone=m["id"], note=m["title"])
                    await NotificationService(self._session).notify(
                        project.owner_id, kind="approval.requested",
                        title=f"Approve milestone '{m['title']}'",
                        body=f"Autonomous project '{project.title}' is waiting for your approval to start this milestone.",
                        resource_type="autonomous_project", resource_id=project.id,
                    )
                continue
            if running >= self._settings.autonomy_max_parallel_milestones:
                break
            tokens_left, cost_left = self._remaining_budget(project, milestones)
            if (tokens_left is not None and tokens_left < _MIN_RUN_TOKENS) or (
                cost_left is not None and cost_left < _MIN_RUN_COST
            ):
                if running == 0:
                    project.status = AutonomyStatus.paused.value
                    project.error = "Project budget exhausted; raise the budget and resume to continue"
                    self._checkpoint(project, "budget_stop", note=project.error)
                    await NotificationService(self._session).notify(
                        project.owner_id, kind="workflow.failed", title=f"'{project.title}' paused: budget reached",
                        body=project.error, resource_type="autonomous_project", resource_id=project.id,
                    )
                break  # otherwise wait for running milestones to release their reservations
            budget = GoalBudget(
                max_tokens=max(min(tokens_left, self._settings.goal_max_tokens), _MIN_RUN_TOKENS) if tokens_left is not None else None,
                max_cost_usd=max(cost_left, _MIN_RUN_COST) if cost_left is not None else None,
            )
            config = project.config or {}
            try:
                async with self._session.begin_nested():
                    run = await self._workflows.start_goal_run(
                        project.owner_id,
                        GoalRunRequest(
                            goal=self._goal_text(project, m, by_id),
                            project_id=project.project_id,
                            budget=budget,
                            require_plan_approval=config.get("require_plan_approval"),
                            critic_model=config.get("critic_model"),
                            verify_output=config.get("verify_output"),
                        ),
                        config_extra={"autonomy_project_id": project.id, "autonomy_milestone": m["id"]},
                    )
            except (ConflictError, QuotaExceededError) as exc:
                logger.info("autonomy_launch_deferred", extra={"project_id": project.id, "reason": exc.error_code})
                break  # capacity/quota: try again on the next tick
            except AppError as exc:
                m["status"], m["error"] = "failed", exc.message[:300]
                self._checkpoint(project, "milestone_failed", milestone=m["id"], note=m["error"])
                continue
            m.update(
                status="running", run_id=run.id, started_at=_now(), error=None,
                reserved_tokens=int((run.budget or {}).get("max_tokens") or 0),
                reserved_cost=float((run.budget or {}).get("max_cost_usd") or 0.0),
            )
            running += 1
            self._checkpoint(project, "milestone_started", milestone=m["id"], run_id=run.id, note=m["title"])

    async def _settle(self, project: AutonomousProject, milestones: builtins.list[dict]) -> None:
        if all(m["status"] in _SATISFIED for m in milestones):
            if project.status != AutonomyStatus.completed.value:
                project.status, project.completed_at, project.error = AutonomyStatus.completed.value, datetime.now(timezone.utc), None
                self._checkpoint(project, "project_completed", note=f"{len(milestones)} milestones")
                await self._notify(project, "workflow.completed", f"'{project.title}' completed", "")
            return
        failed = next((m for m in milestones if m["status"] == "failed"), None)
        if failed is not None and project.status == AutonomyStatus.active.value:
            project.status = AutonomyStatus.blocked.value
            project.error = f"Milestone '{failed['title']}' failed: {failed.get('error') or ''}"[:500]
            self._checkpoint(project, "project_blocked", milestone=failed["id"], note=project.error)
            await self._notify(project, "workflow.failed", f"'{project.title}' needs your attention", project.error)
        elif failed is None and project.status == AutonomyStatus.blocked.value:
            project.status, project.error = AutonomyStatus.active.value, None

    # --- owner controls ------------------------------------------------------

    async def _owned_locked(self, project_id: int, user_id: int) -> AutonomousProject:
        await self.get(project_id, user_id)  # ownership (404 otherwise)
        project = await self._lock(project_id)
        assert project is not None
        return project

    async def _audit(self, action: str, user_id: int, project: AutonomousProject, request, **details) -> None:
        await AuditService(self._session).record(
            action, actor_user_id=user_id, resource_type="autonomous_project",
            resource_id=project.id, details=details, request=request,
        )

    async def pause(self, project_id: int, user_id: int, request: Request | None = None) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        if project.status != AutonomyStatus.active.value:
            raise ConflictError("Only an active project can be paused")
        project.status = AutonomyStatus.paused.value
        for m in project.milestones:
            if m["status"] == "running" and m.get("run_id"):
                try:
                    async with self._session.begin_nested():
                        await self._workflows.pause_run(m["run_id"], user_id)
                except ConflictError:
                    pass  # parked, planned or finished already
        self._checkpoint(project, "project_paused", note="by owner")
        await self._audit("autonomy.project.pause", user_id, project, request)
        await self._session.flush()
        return await self.get(project_id, user_id)

    async def resume(self, project_id: int, user_id: int, request: Request | None = None) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        if project.status != AutonomyStatus.paused.value:
            raise ConflictError("Only a paused project can be resumed")
        project.status, project.error = AutonomyStatus.active.value, None
        for m in project.milestones:
            if m["status"] == "running" and m.get("run_id"):
                run = await self._runs.get_run(m["run_id"])
                if run is not None and run.status == "paused":
                    try:
                        async with self._session.begin_nested():
                            await self._workflows.resume_run(run.id, user_id)
                    except (ConflictError, QuotaExceededError):
                        pass  # the owner can resume the run itself; nothing is lost
        self._checkpoint(project, "project_resumed", note="by owner")
        await self._audit("autonomy.project.resume", user_id, project, request)
        await self.advance(project_id)
        return await self.get(project_id, user_id)

    async def cancel(self, project_id: int, user_id: int, request: Request | None = None) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        if project.status not in LIVE_AUTONOMY_STATUSES:
            raise ConflictError("This project has already finished")
        milestones = copy.deepcopy(project.milestones)
        for m in milestones:
            if m["status"] == "running" and m.get("run_id"):
                try:
                    async with self._session.begin_nested():
                        await self._workflows.cancel_run(m["run_id"], user_id)
                except ConflictError:
                    pass
            if m["status"] in ("pending", "awaiting_approval", "running"):
                m["status"] = "cancelled"
        project.milestones = milestones
        project.status, project.completed_at = AutonomyStatus.cancelled.value, datetime.now(timezone.utc)
        self._checkpoint(project, "project_cancelled", note="by owner")
        await self._audit("autonomy.project.cancel", user_id, project, request)
        await self._session.flush()
        return await self.get(project_id, user_id)

    async def update_budget(
        self, project_id: int, user_id: int, budget: ProjectBudget, request: Request | None = None
    ) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        if project.status != AutonomyStatus.paused.value:
            raise ConflictError("The budget can only be changed while the project is paused")
        project.budget = budget.model_dump(exclude_none=True) or None
        self._checkpoint(project, "budget_changed", note=str(project.budget))
        await self._audit("autonomy.project.budget", user_id, project, request, budget=project.budget)
        await self._session.flush()
        return await self.get(project_id, user_id)

    def _milestone(self, project: AutonomousProject, milestone_id: str) -> tuple[builtins.list[dict], dict]:
        milestones = copy.deepcopy(project.milestones)
        m = next((x for x in milestones if x["id"] == milestone_id), None)
        if m is None:
            raise NotFoundError("Milestone not found")
        return milestones, m

    async def decide_milestone(
        self, project_id: int, user_id: int, milestone_id: str, approve: bool, request: Request | None = None
    ) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        milestones, m = self._milestone(project, milestone_id)
        if m["status"] != "awaiting_approval":
            raise ConflictError("This milestone is not waiting for approval")
        if approve:
            m["approved"], m["status"] = True, "pending"
        else:
            m["status"], m["error"] = "failed", "Rejected by the owner"
        project.milestones = milestones
        self._checkpoint(project, "milestone_approved" if approve else "milestone_rejected", milestone=m["id"], note="by owner")
        await self._audit("autonomy.milestone.decide", user_id, project, request, milestone=m["id"], approved=approve)
        await self.advance(project_id)
        return await self.get(project_id, user_id)

    async def retry_milestone(
        self, project_id: int, user_id: int, milestone_id: str, request: Request | None = None
    ) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        milestones, m = self._milestone(project, milestone_id)
        if m["status"] != "failed":
            raise ConflictError("Only a failed milestone can be retried")
        run = await self._runs.get_run(m["run_id"]) if m.get("run_id") else None
        resumed = False
        if run is not None and run.status == "failed":
            try:
                async with self._session.begin_nested():
                    await self._workflows.retry_run(run.id, user_id)
                resumed = True
            except QuotaExceededError:
                raise
            except ConflictError:
                resumed = False
        m.update(status="running" if resumed else "pending", error=None, attempts=0)
        if not resumed:
            m["run_id"] = None  # a fresh run (a cancelled run cannot be retried)
        project.milestones = milestones
        if project.status == AutonomyStatus.blocked.value:
            project.status, project.error = AutonomyStatus.active.value, None
        self._checkpoint(project, "milestone_retry", milestone=m["id"], note="by owner")
        await self._audit("autonomy.milestone.retry", user_id, project, request, milestone=m["id"])
        await self.advance(project_id)
        return await self.get(project_id, user_id)

    async def skip_milestone(
        self, project_id: int, user_id: int, milestone_id: str, request: Request | None = None
    ) -> AutonomousProject:
        project = await self._owned_locked(project_id, user_id)
        milestones, m = self._milestone(project, milestone_id)
        if m["status"] not in ("failed", "pending", "awaiting_approval"):
            raise ConflictError("Only a failed, pending or approval-gated milestone can be skipped")
        m["status"] = "skipped"
        project.milestones = milestones
        if project.status == AutonomyStatus.blocked.value:
            project.status, project.error = AutonomyStatus.active.value, None
        self._checkpoint(project, "milestone_skipped", milestone=m["id"], note="by owner")
        await self._audit("autonomy.milestone.skip", user_id, project, request, milestone=m["id"])
        await self.advance(project_id)
        return await self.get(project_id, user_id)


async def advance_for_run(session: AsyncSession, run) -> None:
    """Hook for a finished goal run that belongs to an autonomous project.
    Never raises: the project is advanced again by the periodic reconcile
    if this fails, and a failure here must not change the run's outcome."""
    project_id = (run.config or {}).get("autonomy_project_id")
    if not isinstance(project_id, int):
        return
    try:
        async with session.begin_nested():
            service = AutonomyService(session)
            await service.advance(project_id)
    except Exception:
        logger.warning("autonomy_advance_failed", exc_info=True, extra={"project_id": project_id, "run_id": run.id})


async def reconcile_autonomous_projects() -> int:
    """Beat tick: advance every live project (recovers lost hooks, retries
    deferred launches, picks up budget/approval changes). Returns how many
    were advanced."""
    advanced = 0
    async with new_worker_session_context() as session:
        ids = list(
            (
                await session.execute(
                    select(AutonomousProject.id)
                    .where(AutonomousProject.status.in_(LIVE_AUTONOMY_STATUSES))
                    .order_by(AutonomousProject.id)
                    .limit(_RECONCILE_BATCH)
                )
            ).scalars()
        )
        await session.commit()
        for project_id in ids:
            try:
                async with session.begin_nested():
                    service = AutonomyService(session)
                    await service.advance(project_id)
                advanced += 1
            except Exception:
                logger.warning("autonomy_reconcile_failed", exc_info=True, extra={"project_id": project_id})
            await session.commit()
    return advanced
