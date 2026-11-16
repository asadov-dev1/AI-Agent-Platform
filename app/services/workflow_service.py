"""Workflow automation: define a multi-agent pipeline once, run it on
demand or on a schedule.

Creating a run writes the run row, a background job and its outbox row
in one transaction (the same durable hand-off chat and sandbox use); the
job handler in app/workers/job_handlers/workflow_run.py executes it.
Each run carries a snapshot of the definition, so editing a workflow
never changes a run that is in flight or already recorded.
"""
from fastapi import Request
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, QuotaExceededError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.workflows.models import OPEN_RUN_STATUSES, RunStatus, Workflow, WorkflowRun
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.job_repository import JobRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.schemas.workflows import GoalRunRequest, WorkflowDefinition
from app.services.agent_catalog_service import AgentCatalogService
from app.services.audit_service import AuditService
from app.services.quota_service import QuotaService
from app.workers.goal_support import resolve_budget

logger = get_logger(__name__)

WORKFLOW_RUN_JOB = "workflow_run"
_MAX_WORKFLOWS_PER_USER = 100
_SCHEDULER_BATCH = 20


class WorkflowService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = WorkflowRepository(session)

    async def _validate_definition(self, definition: WorkflowDefinition, user_id: int) -> dict:
        if len(definition.steps) > self._settings.workflow_max_steps:
            raise ValidationAppError(
                f"A workflow can have at most {self._settings.workflow_max_steps} steps"
            )
        catalog = AgentCatalogService(self._session, self._settings)
        router = ModelRouter(self._settings)
        for step in definition.steps:
            if not await catalog.is_usable_agent_ref(step.agent_id, user_id):
                raise ValidationAppError(f"Step '{step.id}': unknown agent id {step.agent_id}")
            if step.model is not None and not router.is_allowed_model(step.model):
                raise ValidationAppError(f"Step '{step.id}': model not permitted: {step.model}")
        return definition.model_dump()

    async def create(self, owner_id: int, payload) -> Workflow:
        if await self._repo.count_owned(owner_id) >= _MAX_WORKFLOWS_PER_USER:
            raise ConflictError(f"You already have {_MAX_WORKFLOWS_PER_USER} workflows")
        if payload.project_id is not None:
            member = await ProjectMemberRepository(self._session).get(payload.project_id, owner_id)
            if member is None:
                raise NotFoundError("Project not found")
        definition = await self._validate_definition(payload.definition, owner_id)
        scheduled = payload.is_enabled and payload.schedule_interval_minutes is not None
        return await self._repo.add(
            owner_id=owner_id,
            project_id=payload.project_id,
            name=payload.name,
            description=payload.description,
            definition=definition,
            is_enabled=payload.is_enabled,
            schedule_interval_minutes=payload.schedule_interval_minutes,
            schedule_input=payload.schedule_input,
            # First scheduled run happens one interval from now, never
            # immediately on creation.
            next_run_at=(
                func.now() + func.make_interval(0, 0, 0, 0, 0, payload.schedule_interval_minutes)
                if scheduled
                else None
            ),
        )

    async def get(self, workflow_id: int, owner_id: int) -> Workflow:
        workflow = await self._repo.get_owned(workflow_id, owner_id)
        if workflow is None:
            raise NotFoundError("Workflow not found")
        return workflow

    async def update(self, workflow_id: int, owner_id: int, payload) -> Workflow:
        workflow = await self.get(workflow_id, owner_id)
        changes = payload.model_dump(exclude_unset=True)
        if payload.definition is not None:
            workflow.definition = await self._validate_definition(payload.definition, owner_id)
        for key in ("name", "description", "is_enabled"):
            if changes.get(key) is not None:
                setattr(workflow, key, changes[key])
        schedule_changed = False
        if "schedule_interval_minutes" in changes:
            schedule_changed = (
                changes["schedule_interval_minutes"] != workflow.schedule_interval_minutes
            )
            workflow.schedule_interval_minutes = changes["schedule_interval_minutes"]
        if "schedule_input" in changes:
            workflow.schedule_input = changes["schedule_input"]
        scheduled = workflow.is_enabled and workflow.schedule_interval_minutes is not None
        if not scheduled:
            workflow.next_run_at = None
        elif schedule_changed or workflow.next_run_at is None:
            workflow.next_run_at = func.now() + func.make_interval(
                0, 0, 0, 0, 0, workflow.schedule_interval_minutes
            )
        await self._session.flush()
        return await self.get(workflow_id, owner_id)

    async def delete(self, workflow_id: int, owner_id: int) -> None:
        workflow = await self.get(workflow_id, owner_id)
        if await self._repo.has_open_run(workflow.id):
            raise ConflictError("Cancel the workflow's running run before deleting it")
        await self._repo.delete(workflow)

    async def start_run(
        self,
        workflow: Workflow,
        *,
        run_input: str,
        trigger: str,
        request: Request | None = None,
    ) -> WorkflowRun:
        """Creates a queued run + job + outbox row (no commit)."""
        if not workflow.is_enabled:
            raise ConflictError("This workflow is disabled")
        if await self._repo.has_open_run(workflow.id):
            raise ConflictError("This workflow already has a run in progress")
        await QuotaService(self._session, self._settings).ensure_within_quota(workflow.owner_id)
        run = await self._repo.add_run(
            workflow_id=workflow.id,
            user_id=workflow.owner_id,
            status=RunStatus.queued.value,
            trigger=trigger,
            input=run_input,
            definition=workflow.definition,
        )
        job = await JobRepository(self._session).enqueue(
            WORKFLOW_RUN_JOB, {"run_id": run.id}, workflow.owner_id
        )
        run.job_id = job.id
        await self._session.flush()
        if trigger == "manual":
            await AuditService(self._session).record(
                "workflow.run",
                actor_user_id=workflow.owner_id,
                resource_type="workflow",
                resource_id=workflow.id,
                details={"run_id": run.id},
                request=request,
            )
        return run

    async def start_goal_run(
        self, user_id: int, payload: GoalRunRequest, request: Request | None = None
    ) -> WorkflowRun:
        """Queues an autonomous run: the worker plans the goal into a task
        DAG, delegates the steps, has critics review them and enforces the
        budget (see app/workers/goal_support.py). The run row, job and
        outbox row are written in one transaction, like any workflow run."""
        if payload.project_id is not None:
            member = await ProjectMemberRepository(self._session).get(payload.project_id, user_id)
            if member is None:
                raise NotFoundError("Project not found")
        if await self._repo.count_open_goal_runs(user_id) >= self._settings.goal_max_active_runs_per_user:
            raise ConflictError(
                f"You already have {self._settings.goal_max_active_runs_per_user} goal runs in progress"
            )
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)
        budget = resolve_budget(payload.budget.model_dump(exclude_none=True), self._settings)
        run = await self._repo.add_run(
            workflow_id=None,
            user_id=user_id,
            status=RunStatus.queued.value,
            trigger="goal",
            input=payload.goal,
            goal=payload.goal,
            project_id=payload.project_id,
            budget=budget,
            deadline_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, budget["max_duration_seconds"]),
            definition={"steps": []},
        )
        job = await JobRepository(self._session).enqueue(WORKFLOW_RUN_JOB, {"run_id": run.id}, user_id)
        run.job_id = job.id
        await self._session.flush()
        await AuditService(self._session).record(
            "workflow.goal_run",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={"project_id": payload.project_id, "budget": budget},
            request=request,
        )
        return run

    async def get_run(self, run_id: int, user_id: int) -> WorkflowRun:
        run = await self._repo.get_run_owned(run_id, user_id)
        if run is None:
            raise NotFoundError("Workflow run not found")
        return run

    async def cancel_run(self, run_id: int, user_id: int) -> WorkflowRun:
        run = await self.get_run(run_id, user_id)
        if not await self._repo.transition(
            run.id, RunStatus.cancelled.value, expected=OPEN_RUN_STATUSES, error="Cancelled by user"
        ):
            raise ConflictError("This run has already finished")
        await ApprovalRepository(self._session).expire_for_workflow_run(run.id)
        if run.job_id is not None:
            # The worker's job heartbeat sees this and stops the run.
            await JobRepository(self._session).cancel(run.job_id)
        return await self.get_run(run_id, user_id)

    async def retry_run(
        self,
        run_id: int,
        user_id: int,
        request: Request | None = None,
        budget: dict | None = None,
    ) -> WorkflowRun:
        """Re-queues a FAILED run in place. Steps that completed keep their
        output and are not executed again; failed, skipped and unfinished
        steps run again. The run keeps its id, input and definition
        snapshot; a new job (and outbox row) carries the retry. Cancelled
        runs are not retried -- the user stopped them on purpose."""
        run = await self.get_run(run_id, user_id)
        is_goal = run.trigger == "goal"
        workflow = None if is_goal else await self._repo.get_owned(run.workflow_id, user_id)
        if not is_goal and workflow is None:
            raise NotFoundError("Workflow not found")
        if run.status != RunStatus.failed.value:
            raise ConflictError("Only a failed run can be retried")
        extra: dict = {}
        if is_goal:
            if await self._repo.count_open_goal_runs(user_id) >= self._settings.goal_max_active_runs_per_user:
                raise ConflictError("You already have too many goal runs in progress")
            # A retry gets a fresh time allowance; a token ceiling is the
            # run's total, so a run that stopped on tokens needs a higher one.
            merged = resolve_budget({**(run.budget or {}), **(budget or {})}, self._settings)
            extra = {
                "budget": merged,
                "deadline_at": func.now()
                + func.make_interval(0, 0, 0, 0, 0, 0, merged["max_duration_seconds"]),
            }
        else:
            if not workflow.is_enabled:
                raise ConflictError("This workflow is disabled")
            if await self._repo.has_open_run(workflow.id):
                raise ConflictError("This workflow already has a run in progress")
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)
        kept = [
            step
            for step in run.step_results
            if step.get("status") == "completed" and step.get("output") is not None
        ]
        job = await JobRepository(self._session).enqueue(
            WORKFLOW_RUN_JOB, {"run_id": run.id}, user_id
        )
        if not await self._repo.transition(
            run.id,
            RunStatus.queued.value,
            expected=(RunStatus.failed.value,),
            job_id=job.id,
            error=None,
            completed_at=None,
            step_results=kept,
            **extra,
        ):
            raise ConflictError("This run can no longer be retried")
        await AuditService(self._session).record(
            "workflow.run.retry",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={"workflow_id": workflow.id if workflow else None, "kept_steps": len(kept)},
            request=request,
        )
        return await self.get_run(run_id, user_id)


async def dispatch_due_workflows() -> int:
    """Scheduler tick (Celery Beat): start one run for every enabled
    workflow whose ``next_run_at`` has passed.

    A workflow that still has a run in progress, or whose owner is over
    quota, is skipped for this cycle -- its schedule still advances, so
    missed cycles are dropped rather than queued up behind each other.
    """
    started = 0
    async with new_worker_session_context() as session:
        repo = WorkflowRepository(session)
        service = WorkflowService(session)
        for workflow in await repo.lock_due(_SCHEDULER_BATCH):
            await repo.advance_schedule(workflow.id, workflow.schedule_interval_minutes)
            try:
                async with session.begin_nested():
                    await service.start_run(
                        workflow, run_input=workflow.schedule_input or "", trigger="schedule"
                    )
                started += 1
            except (ConflictError, QuotaExceededError) as exc:
                logger.info(
                    "workflow_schedule_skipped",
                    extra={"workflow_id": workflow.id, "reason": exc.error_code},
                )
        await session.commit()
    return started
