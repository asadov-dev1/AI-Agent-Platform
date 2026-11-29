"""Workflow automation: define a multi-agent pipeline once, run it on
demand or on a schedule.

Creating a run writes the run row, a background job and its outbox row
in one transaction (the same durable hand-off chat and sandbox use); the
job handler in app/workers/job_handlers/workflow_run.py executes it.
Each run carries a snapshot of the definition, so editing a workflow
never changes a run that is in flight or already recorded.
"""
import hashlib
import secrets

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.core.concurrency import ensure_unmodified
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, QuotaExceededError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.approvals.models import ApprovalStatus
from app.domain.workflows.models import (
    LIVE_RUN_STATUSES,
    OPEN_RUN_STATUSES,
    RunStatus,
    Workflow,
    WorkflowRun,
)
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.job_repository import JobRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.schemas.workflows import GoalRunRequest, WorkflowDefinition
from app.services.agent_catalog_service import AgentCatalogService
from app.services.audit_service import AuditService
from app.services.quota_service import QuotaService
from app.workers.goal_support import (
    PLAN_APPROVAL_TOOL,
    decision,
    end_open_steps,
    issue_plan_approval,
    resolve_budget,
)

logger = get_logger(__name__)

WORKFLOW_RUN_JOB = "workflow_run"
MAX_CHAIN_DEPTH = 3
BUILTIN_TEMPLATES = [
    {
        "key": "research-and-write",
        "name": "Research and write",
        "description": "Research a topic, then write a polished summary.",
        "definition": {"steps": [
            {"id": "research", "name": "Research", "agent_id": "research_agent", "prompt": "Research: {{input}}", "depends_on": [], "retries": 1, "position": {"x": 40, "y": 60}},
            {"id": "write", "name": "Write", "agent_id": "writer_agent", "prompt": "Write a clear summary from this research:\n{{steps.research.output}}", "depends_on": ["research"], "position": {"x": 360, "y": 60}},
        ]},
    },
    {
        "key": "parallel-analysis",
        "name": "Parallel analysis + merge",
        "description": "Two agents work in parallel; a writer merges the results.",
        "definition": {"steps": [
            {"id": "facts", "name": "Gather facts", "agent_id": "research_agent", "prompt": "Collect key facts about: {{input}}", "depends_on": [], "on_error": "continue", "position": {"x": 40, "y": 20}},
            {"id": "risks", "name": "List risks", "agent_id": "general_agent", "prompt": "List risks and caveats of: {{input}}", "depends_on": [], "on_error": "continue", "position": {"x": 40, "y": 180}},
            {"id": "merge", "name": "Merge", "agent_id": "writer_agent", "prompt": "Combine into one brief.\nFacts:\n{{steps.facts.output}}\nRisks:\n{{steps.risks.output}}", "depends_on": ["facts", "risks"], "position": {"x": 380, "y": 100}},
        ]},
    },
    {
        "key": "draft-refine-loop",
        "name": "Draft and refine (loop)",
        "description": "Drafts, then loops the editor until the text is marked APPROVED.",
        "definition": {"steps": [
            {"id": "draft", "name": "Draft", "agent_id": "writer_agent", "prompt": "Draft: {{input}}", "depends_on": [], "position": {"x": 40, "y": 60}},
            {"id": "refine", "name": "Refine until approved", "agent_id": "writer_agent", "prompt": "Improve this draft. End with the word APPROVED when it is final.\n{{steps.draft.output}}", "depends_on": ["draft"], "loop": {"until": {"source": "output", "op": "contains", "value": "APPROVED"}, "max_iterations": 3}, "position": {"x": 360, "y": 60}},
        ]},
    },
]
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
            is_template=payload.is_template,
            **await self._trigger_fields(owner_id, None, payload),
            # First scheduled run happens one interval from now, never
            # immediately on creation.
            next_run_at=(
                func.now() + func.make_interval(0, 0, 0, 0, 0, payload.schedule_interval_minutes)
                if scheduled
                else None
            ),
        )

    async def _trigger_fields(self, owner_id: int, workflow_id: int | None, payload) -> dict:
        """Validated event/chain trigger columns from a create/update payload."""
        changes = payload.model_dump(exclude_unset=True)
        fields: dict = {}
        if "trigger_event" in changes:
            fields["trigger_event"] = changes["trigger_event"]
        if "chain_source_id" in changes or "chain_on" in changes:
            source_id = changes.get("chain_source_id")
            if source_id is not None:
                if source_id == workflow_id:
                    raise ValidationAppError("A workflow cannot chain from itself")
                if await self._repo.get_owned(source_id, owner_id) is None:
                    raise NotFoundError("Chain source workflow not found")
                fields["chain_on"] = changes.get("chain_on") or "completed"
            else:
                fields["chain_on"] = None
            fields["chain_source_id"] = source_id
        return fields

    async def get(self, workflow_id: int, owner_id: int) -> Workflow:
        workflow = await self._repo.get_owned(workflow_id, owner_id)
        if workflow is None:
            raise NotFoundError("Workflow not found")
        return workflow

    async def update(self, workflow_id: int, owner_id: int, payload) -> Workflow:
        workflow = await self.get(workflow_id, owner_id)
        await ensure_unmodified(self._session, workflow, payload.expected_updated_at, "workflow")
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
        if changes.get("is_template") is not None:
            workflow.is_template = changes["is_template"]
        for key, value in (await self._trigger_fields(owner_id, workflow.id, payload)).items():
            setattr(workflow, key, value)
        if workflow.is_template:
            workflow.next_run_at = None
        scheduled = (
            workflow.is_enabled and not workflow.is_template
            and workflow.schedule_interval_minutes is not None
        )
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
        config: dict | None = None,
    ) -> WorkflowRun:
        """Creates a queued run + job + outbox row (no commit)."""
        if workflow.is_template:
            raise ConflictError("Templates cannot be run; duplicate it into a workflow first")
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
            config=config,
        )
        job = await JobRepository(self._session).enqueue(
            WORKFLOW_RUN_JOB, {"run_id": run.id, "attempt": run.attempt}, workflow.owner_id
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
        self,
        user_id: int,
        payload: GoalRunRequest,
        request: Request | None = None,
        config_extra: dict | None = None,
    ) -> WorkflowRun:
        """Queues an autonomous run: the worker plans the goal into a task
        DAG, delegates the steps, has critics review them and enforces the
        budget (see app/workers/goal_support.py). The run row, job and
        outbox row are written in one transaction, like any workflow run."""
        if payload.project_id is not None:
            member = await ProjectMemberRepository(self._session).get(payload.project_id, user_id)
            if member is None:
                raise NotFoundError("Project not found")
        await self._ensure_goal_capacity(user_id, extra_live=True)
        if payload.critic_model is not None and not self._critic_model_allowed(payload.critic_model):
            raise ValidationAppError(f"Critic model not permitted: {payload.critic_model}")
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)
        budget = resolve_budget(payload.budget.model_dump(exclude_none=True), self._settings)
        config = {
            "require_plan_approval": (
                self._settings.goal_require_plan_approval
                if payload.require_plan_approval is None
                else payload.require_plan_approval
            ),
            "critic_model": payload.critic_model,
            **({"verify_output": payload.verify_output} if payload.verify_output is not None else {}),
            # Set by callers built on goal runs (the Research Lab's
            # ``mode``); never taken from the request body.
            **(config_extra or {}),
        }
        run = await self._repo.add_run(
            workflow_id=None,
            user_id=user_id,
            status=RunStatus.queued.value,
            trigger="goal",
            input=payload.goal,
            goal=payload.goal,
            project_id=payload.project_id,
            budget=budget,
            config=config,
            deadline_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, budget["max_duration_seconds"]),
            definition={"steps": []},
        )
        job = await JobRepository(self._session).enqueue(
            WORKFLOW_RUN_JOB, {"run_id": run.id, "attempt": run.attempt}, user_id
        )
        run.job_id = job.id
        await self._session.flush()
        await AuditService(self._session).record(
            "workflow.goal_run",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={"project_id": payload.project_id, "budget": budget, "config": config},
            request=request,
        )
        return run

    async def get_run(self, run_id: int, user_id: int) -> WorkflowRun:
        run = await self._repo.get_run_owned(run_id, user_id)
        if run is None:
            raise NotFoundError("Workflow run not found")
        return run

    async def _ensure_goal_capacity(self, user_id: int, *, extra_live: bool = False) -> None:
        """Caps: goal runs a worker is on (queued/running), and all
        unfinished ones including parked plans and paused runs."""
        if await self._repo.count_open_goal_runs(user_id) >= self._settings.goal_max_active_runs_per_user:
            raise ConflictError(
                f"You already have {self._settings.goal_max_active_runs_per_user} goal runs in progress"
            )
        if extra_live and await self._repo.count_live_goal_runs(user_id) >= self._settings.goal_max_live_runs_per_user:
            raise ConflictError(
                f"You already have {self._settings.goal_max_live_runs_per_user} unfinished goal runs; "
                "finish or cancel some first"
            )

    def _critic_model_allowed(self, model: str) -> bool:
        # With a separate critic endpoint the model id belongs to that
        # provider and cannot be checked against this platform's list.
        return bool(self._settings.goal_critic_base_url) or ModelRouter(self._settings).is_allowed_model(model)

    async def _goal_run(self, run_id: int, user_id: int) -> WorkflowRun:
        run = await self.get_run(run_id, user_id)
        if run.trigger != "goal":
            raise ConflictError("This action applies to goal runs only")
        return run

    def _seconds_allowance(self, run: WorkflowRun) -> int:
        """Wall-clock time a resumed run still has: what was left when it
        was parked (waiting for a human never burns the deadline)."""
        config = run.config or {}
        budget = run.budget or {}
        left = config.get("seconds_left")
        return max(int(left if left is not None else budget.get("max_duration_seconds", 60)), 30)

    async def _requeue(
        self, run: WorkflowRun, user_id: int, *, expected: tuple[str, ...], **values
    ) -> int:
        """Parked/failed -> queued under a new attempt, with a fresh job."""
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)
        # Read before the UPDATE: the ORM synchronises the identity-mapped
        # row, so run.attempt already holds the new value afterwards.
        next_attempt = run.attempt + 1
        job = await JobRepository(self._session).enqueue(
            WORKFLOW_RUN_JOB, {"run_id": run.id, "attempt": next_attempt}, user_id
        )
        attempt = await self._repo.requeue(run.id, expected=expected, job_id=job.id, **values)
        if attempt is None:
            raise ConflictError("This run can no longer be changed")
        # The payload carries next_attempt; it must equal the row's new
        # token (it does unless a concurrent requeue won, which the
        # guarded update above has already refused).
        if attempt != next_attempt:
            raise ConflictError("This run was changed concurrently; try again")
        return attempt

    async def cancel_run(self, run_id: int, user_id: int) -> WorkflowRun:
        run = await self.get_run(run_id, user_id)
        if not await self._repo.transition(
            run.id,
            RunStatus.cancelled.value,
            expected=LIVE_RUN_STATUSES,
            error="Cancelled by user",
            # The worker stops at its next safe point without writing again
            # (it is fenced by the status), so the record is closed here.
            step_results=end_open_steps(run.step_results, "cancelled"),
            decisions=[
                *(run.decisions or []),
                decision("cancelled", by="user", from_status=run.status,
                         completed=[s.get("id") for s in run.step_results or [] if s.get("status") == "completed"]),
            ],
        ):
            raise ConflictError("This run has already finished")
        await ApprovalRepository(self._session).expire_for_workflow_run(run.id)
        if run.job_id is not None:
            # The worker's job heartbeat sees this and stops the run.
            await JobRepository(self._session).cancel(run.job_id)
        return await self.get_run(run_id, user_id)

    # --- plan approval ------------------------------------------------------

    async def edit_plan(self, run_id: int, user_id: int, definition: WorkflowDefinition, request=None) -> WorkflowRun:
        """Replaces the generated plan while it awaits approval. The edited
        plan is validated like any workflow (known agents, allowed models,
        acyclic, step cap) and a fresh approval is issued, so an approval
        can never apply to a plan the user has not seen."""
        run = await self._goal_run(run_id, user_id)
        if run.status != RunStatus.planned.value:
            raise ConflictError("Only a plan awaiting approval can be edited")
        validated = await self._validate_definition(definition, user_id)
        if not await self._repo.save_definition(
            run.id, validated, expected=(RunStatus.planned.value,), attempt=run.attempt
        ):
            raise ConflictError("This plan can no longer be edited")
        run.definition = validated
        approval_id = await issue_plan_approval(self._session, self._settings, run, validated)
        config = {**(run.config or {}), "plan_approval_id": approval_id}
        await self._repo.transition(
            run.id,
            RunStatus.planned.value,
            expected=(RunStatus.planned.value,),
            config=config,
            decisions=[*run.decisions, decision("plan_edited", steps=len(validated["steps"]), approval_id=approval_id)],
        )
        await AuditService(self._session).record(
            "workflow.plan.edit",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={"steps": len(validated["steps"])},
            request=request,
        )
        return await self.get_run(run_id, user_id)

    async def decide_plan(
        self, run_id: int, user_id: int, approve: bool, reason: str | None = None, request=None
    ) -> WorkflowRun:
        """Approve or reject the pending plan through the approvals
        infrastructure (same compare-and-set, expiry and audit trail as a
        tool approval), then resume or end the run accordingly."""
        run = await self._goal_run(run_id, user_id)
        approval_id = (run.config or {}).get("plan_approval_id")
        if run.status != RunStatus.planned.value or approval_id is None:
            raise ConflictError("This run has no plan awaiting approval")
        approvals = ApprovalRepository(self._session)
        if not await approvals.decide(
            approval_id,
            user_id,
            ApprovalStatus.approved.value if approve else ApprovalStatus.rejected.value,
            reason,
        ):
            raise ConflictError(
                "The plan approval was already decided or has expired; edit the plan to request it again"
            )
        await AuditService(self._session).record(
            f"approval.{'approved' if approve else 'rejected'}",
            actor_user_id=user_id,
            resource_type="approval",
            resource_id=approval_id,
            details={"tool_id": PLAN_APPROVAL_TOOL, "workflow_run_id": run.id},
            request=request,
        )
        await self.apply_plan_decision(run, approve, reason)
        return await self.get_run(run_id, user_id)

    async def apply_plan_decision(self, run: WorkflowRun, approve: bool, reason: str | None) -> None:
        """Moves a run whose plan approval was just decided (here or via
        POST /approvals/{id}/approve|reject) out of ``planned``."""
        if approve:
            deadline = func.now() + func.make_interval(0, 0, 0, 0, 0, 0, self._seconds_allowance(run))
            await self._requeue(
                run,
                run.user_id,
                expected=(RunStatus.planned.value,),
                deadline_at=deadline,
                decisions=[*run.decisions, decision("plan_approved")],
            )
        else:
            await self._repo.transition(
                run.id,
                RunStatus.cancelled.value,
                expected=(RunStatus.planned.value,),
                error=f"Plan rejected{': ' + reason if reason else ''}",
                decisions=[*run.decisions, decision("plan_rejected", reason=reason)],
            )

    # --- step approval ------------------------------------------------------

    async def _pending_step_approvals(self, run: WorkflowRun) -> list[int]:
        """Approval ids of the steps this parked run waits on that are
        still undecided (expired ones are not: resuming re-asks them)."""
        config = run.config or {}
        approvals = config.get("step_approvals") or {}
        repo = ApprovalRepository(self._session)
        pending = []
        for step_id in config.get("awaiting_approval") or []:
            approval_id = approvals.get(step_id)
            found = await repo.get_status(int(approval_id)) if approval_id is not None else None
            if found is not None and found[0] == ApprovalStatus.pending.value:
                pending.append(int(approval_id))
        return pending

    async def apply_step_decision(self, run: WorkflowRun, approval_id: int, approve: bool) -> None:
        """A step checkpoint was just decided (POST /approvals/{id}/...).
        Once every step the run waits on is decided, it is re-queued under
        a new attempt: the worker runs approved steps, records rejected
        ones as failed (or carries on past them with ``on_error:
        continue``) and never re-runs completed steps. The decision itself
        is the approvals row; compare-and-set there makes it single-use."""
        config = run.config or {}
        if run.status != RunStatus.paused.value or approval_id not in (config.get("step_approvals") or {}).values():
            return
        step_id = next(k for k, v in config["step_approvals"].items() if v == approval_id)
        decisions = [*(run.decisions or []), decision("step_decided", step=step_id, approved=approve)]
        if await self._pending_step_approvals(run):
            await self._repo.transition(
                run.id, RunStatus.paused.value, expected=(RunStatus.paused.value,), decisions=decisions
            )
            return
        extra: dict = {"decisions": decisions}
        if run.trigger == "goal":
            extra["deadline_at"] = func.now() + func.make_interval(0, 0, 0, 0, 0, 0, self._seconds_allowance(run))
        await self._requeue(run, run.user_id, expected=(RunStatus.paused.value,), **extra)

    # --- pause / resume -----------------------------------------------------

    async def pause_run(self, run_id: int, user_id: int, request=None) -> WorkflowRun:
        """Queued runs park at once; a running run is asked to park and
        does so at its next safe point (between steps/waves -- steps in
        flight finish and their results are kept)."""
        run = await self.get_run(run_id, user_id)
        if run.status == RunStatus.queued.value:
            if run.job_id is not None:
                await JobRepository(self._session).cancel(run.job_id)
            await self._repo.transition(
                run.id,
                RunStatus.paused.value,
                expected=(RunStatus.queued.value,),
                decisions=[*run.decisions, decision("paused", by="user")],
            )
        elif run.status == RunStatus.running.value:
            await self._repo.request_pause(run.id)
        else:
            raise ConflictError("Only a queued or running run can be paused")
        await AuditService(self._session).record(
            "workflow.run.pause",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={},
            request=request,
        )
        return await self.get_run(run_id, user_id)

    async def resume_run(self, run_id: int, user_id: int, request=None) -> WorkflowRun:
        run = await self.get_run(run_id, user_id)
        if run.status != RunStatus.paused.value:
            raise ConflictError("Only a paused run can be resumed")
        if await self._pending_step_approvals(run):
            # The approval decision is what releases this run; a plain
            # resume must not step around the human checkpoint.
            raise ConflictError("This run is waiting for a step approval; approve or reject it")
        if run.trigger == "goal":
            await self._ensure_goal_capacity(user_id)
            deadline = func.now() + func.make_interval(0, 0, 0, 0, 0, 0, self._seconds_allowance(run))
            await self._requeue(
                run,
                user_id,
                expected=(RunStatus.paused.value,),
                deadline_at=deadline,
                decisions=[*run.decisions, decision("resumed", by="user")],
            )
        else:
            await self._requeue(run, user_id, expected=(RunStatus.paused.value,))
        await AuditService(self._session).record(
            "workflow.run.resume",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={},
            request=request,
        )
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
        snapshot; a new job (and outbox row) carries the retry under a new
        attempt number, which fences any lingering worker of the failed
        attempt out. Cancelled runs are not retried -- the user stopped
        them on purpose. Spend is cumulative: the token/cost total carries
        over, so a retry cannot be used to dodge the budget."""
        run = await self.get_run(run_id, user_id)
        is_goal = run.trigger == "goal"
        workflow = None if is_goal else await self._repo.get_owned(run.workflow_id, user_id)
        if not is_goal and workflow is None:
            raise NotFoundError("Workflow not found")
        if run.status != RunStatus.failed.value:
            raise ConflictError("Only a failed run can be retried")
        extra: dict = {}
        if is_goal:
            await self._ensure_goal_capacity(user_id)
            # A retry gets a fresh time allowance; a token ceiling is the
            # run's total, so a run that stopped on tokens needs a higher one.
            merged = resolve_budget({**(run.budget or {}), **(budget or {})}, self._settings)
            extra = {
                "budget": merged,
                "deadline_at": func.now()
                + func.make_interval(0, 0, 0, 0, 0, 0, merged["max_duration_seconds"]),
                "decisions": [*run.decisions, decision("retry", budget=merged)],
            }
        else:
            if not workflow.is_enabled:
                raise ConflictError("This workflow is disabled")
            if await self._repo.has_open_run(workflow.id):
                raise ConflictError("This workflow already has a run in progress")
        kept = [
            step
            for step in run.step_results
            if step.get("status") == "completed" and step.get("output") is not None
        ]
        await self._requeue(
            run, user_id, expected=(RunStatus.failed.value,), step_results=kept, **extra
        )
        await AuditService(self._session).record(
            "workflow.run.retry",
            actor_user_id=user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            details={"workflow_id": workflow.id if workflow else None, "kept_steps": len(kept)},
            request=request,
        )
        return await self.get_run(run_id, user_id)


    # --- templates, duplication, triggers ------------------------------------

    async def duplicate(self, workflow_id: int, owner_id: int, name: str | None = None) -> Workflow:
        """Copies definition and description only; triggers are not copied
        (a duplicate must not silently start firing on the same schedule,
        webhook or chain), and the copy is a normal, runnable workflow."""
        source = await self.get(workflow_id, owner_id)
        return await self._copy(owner_id, source.name, source.description, source.definition, source.project_id, name)

    async def _copy(self, owner_id, name, description, definition, project_id, new_name) -> Workflow:
        if await self._repo.count_owned(owner_id) >= _MAX_WORKFLOWS_PER_USER:
            raise ConflictError(f"You already have {_MAX_WORKFLOWS_PER_USER} workflows")
        validated = await self._validate_definition(WorkflowDefinition.model_validate(definition), owner_id)
        return await self._repo.add(
            owner_id=owner_id,
            project_id=project_id,
            name=(new_name or f"{name} (copy)")[:120],
            description=description,
            definition=validated,
            is_enabled=True,
            is_template=False,
        )

    async def import_definition(self, owner_id: int, name: str, description: str, definition: dict) -> Workflow:
        """Creates a runnable workflow from an already-reviewed definition
        (marketplace template install); validated like any other."""
        return await self._copy(owner_id, name, description, definition, None, name)

    async def list_templates(self, owner_id: int) -> list[dict]:
        items = [{**t, "builtin": True, "workflow_id": None} for t in BUILTIN_TEMPLATES]
        for w in await self._repo.list_templates(owner_id):
            items.append(
                {"key": f"user-{w.id}", "name": w.name, "description": w.description,
                 "definition": w.definition, "builtin": False, "workflow_id": w.id}
            )
        return items

    async def instantiate_template(self, key: str, owner_id: int, name: str | None) -> Workflow:
        if key.startswith("user-") and key[5:].isdigit():
            return await self.duplicate(int(key[5:]), owner_id, name)
        template = next((t for t in BUILTIN_TEMPLATES if t["key"] == key), None)
        if template is None:
            raise NotFoundError("Template not found")
        return await self._copy(owner_id, template["name"], template["description"], template["definition"], None, name or template["name"])

    async def rotate_webhook(self, workflow_id: int, owner_id: int, request=None) -> str:
        """Creates/rotates the webhook secret; returned once, stored hashed."""
        workflow = await self.get(workflow_id, owner_id)
        if workflow.is_template:
            raise ConflictError("Templates cannot have triggers")
        secret = secrets.token_urlsafe(32)
        workflow.webhook_secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        await self._session.flush()
        await AuditService(self._session).record(
            "workflow.webhook.rotate", actor_user_id=owner_id, resource_type="workflow",
            resource_id=workflow.id, details={}, request=request,
        )
        return secret

    async def revoke_webhook(self, workflow_id: int, owner_id: int) -> None:
        workflow = await self.get(workflow_id, owner_id)
        workflow.webhook_secret_hash = None
        await self._session.flush()

    async def run_from_webhook(self, secret: str, run_input: str, request=None) -> WorkflowRun:
        workflow = await self._repo.get_by_webhook_hash(hashlib.sha256(secret.encode()).hexdigest())
        if workflow is None:
            raise NotFoundError("Webhook not found")
        run = await self.start_run(workflow, run_input=run_input, trigger="webhook", request=request)
        await AuditService(self._session).record(
            "workflow.webhook.run", actor_user_id=workflow.owner_id, resource_type="workflow",
            resource_id=workflow.id, details={"run_id": run.id}, request=request,
        )
        return run

    async def emit_event(self, owner_id: int, name: str, run_input: str) -> list[WorkflowRun]:
        runs = []
        for workflow in await self._repo.list_by_event(owner_id, name):
            try:
                async with self._session.begin_nested():
                    runs.append(await self.start_run(workflow, run_input=run_input, trigger="event",
                                                     config={"event": name}))
            except (ConflictError, QuotaExceededError) as exc:
                logger.info("workflow_event_skipped", extra={"workflow_id": workflow.id, "reason": exc.error_code})
        return runs

    async def start_chained(self, run: WorkflowRun, outcome: str, text: str) -> int:
        """Starts workflows chained to the finished run's workflow; the
        run's output is their input. Depth-limited against cycles."""
        if run.workflow_id is None:
            return 0
        depth = int((run.config or {}).get("chain_depth", 0))
        if depth >= MAX_CHAIN_DEPTH:
            logger.warning("workflow_chain_depth_exceeded", extra={"run_id": run.id})
            return 0
        started = 0
        for workflow in await self._repo.list_chained(run.workflow_id, outcome):
            try:
                async with self._session.begin_nested():
                    await self.start_run(
                        workflow,
                        run_input=text[:8000],
                        trigger="chain",
                        config={"chain_depth": depth + 1, "chain_from_run": run.id},
                    )
                started += 1
            except (ConflictError, QuotaExceededError) as exc:
                logger.info("workflow_chain_skipped", extra={"workflow_id": workflow.id, "reason": exc.error_code})
        return started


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
