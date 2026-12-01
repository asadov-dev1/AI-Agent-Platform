"""Executes one workflow run (job type ``workflow_run``).

The run's definition is a DAG of agent steps. Steps whose dependencies
are complete run concurrently (bounded by WORKFLOW_MAX_PARALLEL_STEPS);
each step is one tool-enabled agent call whose prompt is the step's
template with ``{{input}}`` and ``{{steps.<id>.output}}`` filled in.

* Failure is fail-fast: when a step fails, steps that have not started
  are marked ``skipped`` and the run fails with that step's error.
* Progress is durable: ``step_results`` is saved after every step, so
  the API shows a run advancing while it executes.
* Resumable: the handler is registered ``resumable``, so if the worker
  dies mid-run the stale-job reaper re-queues the job and the next attempt
  continues from ``step_results`` -- completed steps keep their output and
  are not re-executed (no repeated provider spend or tool side effects);
  steps that were in flight, failed or skipped run again. The same
  mechanism serves a user retry of a failed run
  (WorkflowService.retry_run). A step that was mid-execution when the
  worker died is therefore at-least-once.
* Fenced: the run row carries an ``attempt`` number that is bumped every
  time the run is re-queued (approval, resume, retry) and is copied into
  the job payload. Every write of this handler is conditional on it, and
  the handler re-checks it (and cancel / pause requests) before each wave
  of steps, so a worker that outlived its attempt cannot change -- or even
  keep working on -- a newer one.
* Parks instead of blocking: a goal run whose plan needs approval ends this
  job in ``planned`` and a run asked to pause ends it in ``paused``; no
  worker waits for a human. Approving/resuming enqueues a fresh job.
* All steps share one provider client, so model fallback applies and
  the run's usage is recorded once, costed per model actually used.
"""
import dataclasses
from collections.abc import Awaitable, Callable
import asyncio
import re
import time
from decimal import Decimal

from sqlalchemy import update

from app.agents.base_agent import BaseAgent
from app.agents.adaptive_router import AdaptiveModelRouter, task_type_for_agent
from app.agents.model_router import ModelRouter
from app.agents.planner import Planner
from app.agents.research_analyst import ResearchError
from app.agents.research_planner import ResearchPlanner
from app.agents.context_assembler import fit_step_context
from app.agents.critic import CriticPanel
from app.agents.verifier import RequirementsVerifier
from app.agents.merger import Merger
from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.exceptions import AppError, ProviderError, QuotaExceededError
from app.schemas.task_analysis import ComplexityLevel
from app.core.logging import get_logger
from app.domain.workflows.models import LIVE_RUN_STATUSES, OPEN_RUN_STATUSES, RunStatus, WorkflowRun
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.research_repository import ResearchRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.schemas.review import ToolEvidence
from app.services.agent_performance_service import AgentPerformanceService
from app.services.autonomy_service import advance_for_run
from app.services.notification_service import NotificationService
from app.services.quota_service import QuotaService
from app.services.usage_service import UsageService
from app.services.workflow_service import WORKFLOW_RUN_JOB, WorkflowService
from app.tools.base import ToolContext
from app.tools.idempotency import OperationLedger, OperationScope
from app.tools.registry import ToolRegistry
from app.workers.approval_gate import WorkflowApprovalGate
from app.schemas.workflows import dependency_graph_error
from app.workers.goal_support import (
    RunBudget,
    build_step_preamble,
    decision,
    end_open_steps,
    estimate_cost,
    issue_plan_approval,
    issue_step_approval,
    recall_project_context,
    recall_project_knowledge,
    remember_outcome,
)
from app.repositories.job_repository import JobRepository
from app.workers.jobs import JobHandler, register_job_handler
from app.workers.research_support import finalize_research, ingest_tool_evidence
from app.workers.code_support import coding_plan, finalize_code_task, settle_code_task
from app.repositories.code_repository import CodeRepository

logger = get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_STEP_OUTPUT_MAX_CHARS = 20_000
_EVIDENCE_ITEMS = 6
_EVIDENCE_OUTPUT_CHARS = 400
_MAX_FALLBACK_DECISIONS = 20
_TOOL_REGISTRY = ToolRegistry()


def render_prompt(template: str, run_input: str, outputs: dict[str, str]) -> str:
    """Fills ``{{input}}`` and ``{{steps.<id>.output}}``. Substituted
    text is inserted literally and is never scanned for placeholders
    again, so a step's output cannot inject further substitutions."""

    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key == "input":
            return run_input
        parts = key.split(".")
        if len(parts) == 3 and parts[0] == "steps" and parts[2] == "output":
            return outputs.get(parts[1], "")
        return match.group(0)

    return _PLACEHOLDER_RE.sub(replace, template)


def final_output(steps: list[dict], outputs: dict[str, str]) -> str:
    """Output of the sink steps (those nothing depends on)."""
    depended_on = {dep for step in steps for dep in step.get("depends_on", [])}
    sinks = [step for step in steps if step["id"] not in depended_on and outputs.get(step["id"])]
    if len(sinks) == 1:
        return outputs[sinks[0]["id"]]
    return "\n\n".join(
        f"## {step.get('name') or step['id']}\n{outputs[step['id']]}" for step in sinks
    )


def eval_condition(cond: dict, run_input: str, outputs: dict[str, str], own: str | None) -> bool:
    """Evaluates a declarative step condition (no eval, no regex):
    case-insensitive contains/equals/emptiness over the run input, a
    dependency's output, or the step's own latest output."""
    source = cond["source"]
    if source == "input":
        text = run_input
    elif source == "output":
        text = own or ""
    else:
        text = outputs.get(source.split(".")[1], "")
    text, value = text.strip().lower(), str(cond.get("value", "")).strip().lower()
    return {
        "contains": value in text,
        "not_contains": value not in text,
        "equals": text == value,
        "not_equals": text != value,
        "is_empty": not text,
        "not_empty": bool(text),
    }[cond["op"]]


def _loop_prompt(prompt: str, previous: str) -> str:
    return (
        f"{prompt}\n\n--- Your previous output did not yet meet the loop's exit condition ---\n"
        f"<previous_output>\n{previous[:3000]}\n</previous_output>\n"
        "Continue from it and produce an improved, complete answer."
    )


def _revision_prompt(prompt: str, previous: str, feedback: str) -> str:
    return (
        f"{prompt}\n\n--- An independent reviewer rejected your previous attempt ---\n"
        f"<reviewer_feedback>\n{feedback}\n</reviewer_feedback>\n"
        f"<previous_attempt>\n{previous[:3000]}\n</previous_attempt>\n"
        "Produce a corrected, complete answer that addresses the feedback."
    )


class _Deadline(Exception):
    """The run's wall-clock deadline passed while a step was running."""


class _Rejected(Exception):
    """The critic rejected a step and no revision is left (or allowed)."""


class _Superseded(Exception):
    """The run was cancelled, or a newer attempt took it over, while this
    worker was inside a step: stop without touching the run."""


class _EvidenceRecorder:
    """on_tool_call callback collecting the platform's own tool-call
    record, which the critic uses as authoritative evidence.

    With ``guard``, BaseAgent's ``started`` hook awaits it right before
    each tool runs, so no tool (and none of its side effects) starts after
    the run was cancelled or superseded; the wave-boundary check alone
    would let a running step keep calling tools until it finished."""

    def __init__(self, guard: Callable[[], Awaitable[None]] | None = None) -> None:
        self.items: list[ToolEvidence] = []
        self._guard = guard

    async def started(self, tool_id, arguments) -> None:
        if self._guard is not None:
            await self._guard()

    async def __call__(self, tool_id, arguments, output, succeeded) -> None:
        self.items.append(
            ToolEvidence(
                tool_id=tool_id,
                arguments=arguments if isinstance(arguments, dict) else {},
                output=output if isinstance(output, str) else "",
                succeeded=bool(succeeded),
            )
        )


def _evidence_digest(items: list[ToolEvidence]) -> list[dict]:
    """Compact tool-call record kept on the step result: what the merger
    and the user can later use to see why an output is trusted."""
    return [
        {
            "tool_id": item.tool_id,
            "succeeded": item.succeeded,
            "output": item.output[:_EVIDENCE_OUTPUT_CHARS],
        }
        for item in items[-_EVIDENCE_ITEMS:]
    ]


def _merge_usage(*maps: dict) -> dict:
    merged: dict[str, LLMUsage] = {}
    for usage_map in maps:
        for model, usage in usage_map.items():
            total = merged.setdefault(model, LLMUsage())
            total.input_tokens += usage.input_tokens
            total.output_tokens += usage.output_tokens
            total.total_tokens += usage.total_tokens
    return merged


async def _run(session, job) -> None:
    try:
        await _run_attempt(session, job)
    except _Superseded:
        # A tool was about to start after the run was cancelled or taken
        # over. The run row belongs to the canceller / the newer attempt:
        # nothing is written here.
        await session.rollback()
        logger.info("workflow_run_worker_superseded_before_tool", extra={"job_id": job.id})


async def _run_attempt(session, job) -> None:
    settings = get_settings()
    repo = WorkflowRepository(session)
    run_id = job.payload.get("run_id")
    run = await repo.get_run(run_id) if isinstance(run_id, int) else None
    if run is None or run.status not in OPEN_RUN_STATUSES:
        return
    # The fencing token this job was queued with (jobs queued before
    # fencing existed carry none: they belong to the row's current attempt).
    payload_attempt = job.payload.get("attempt")
    attempt: int = run.attempt if payload_attempt is None else int(payload_attempt)
    if attempt != run.attempt:
        logger.warning(
            "workflow_run_stale_job_ignored",
            extra={"run_id": run.id, "job_attempt": attempt, "run_attempt": run.attempt},
        )
        return
    recovering = False
    if run.status == RunStatus.queued.value:
        if not await repo.transition(
            run.id, RunStatus.running.value, expected=(RunStatus.queued.value,), attempt=attempt
        ):
            await session.rollback()
            return
    else:
        # 'running': the previous holder of this attempt is presumed dead
        # (the reaper re-queued its job). Take the run over under a new
        # fencing token so that holder -- if it is in fact still alive --
        # can no longer write, then resume from the durable checkpoint.
        taken = await repo.take_over(run.id, attempt=attempt, job_id=job.id)
        if taken is None:
            await session.rollback()
            return
        attempt, recovering = taken, True
    await session.commit()

    from app.domain.workflows.models import Workflow

    is_goal = run.trigger == "goal"
    workflow = await session.get(Workflow, run.workflow_id) if run.workflow_id else None
    project_id = workflow.project_id if workflow is not None else run.project_id
    # Organization agent policy, read once for this attempt. Every agent the
    # run executes -- stored steps, planner delegations, fallbacks, the
    # verification remediation -- must pass it (workflow steps are chosen
    # long before they run, so the creation-time picture is not enough).
    from app.services.organization_policy_service import OrganizationPolicyService

    agent_permitted = await OrganizationPolicyService(session).agent_policy_for_project(project_id)
    wf_name = (
        workflow.name
        if workflow is not None
        else f"Goal run #{run.id}" if is_goal else f"#{run.workflow_id}"
    )
    run_config = dict(run.config or {})
    budget = RunBudget.from_run(run)
    decisions: list[dict] = list(run.decisions or [])
    # Requests left by a previous attempt (its worker died) are moot.
    await ApprovalRepository(session).expire_for_workflow_run(run.id)
    catalog = AgentCatalogService(session, settings)
    # Research Lab runs: the research session this goal run executes for.
    research = (
        await ResearchRepository(session).get_by_run(run.id)
        if is_goal and run_config.get("mode") == "research"
        else None
    )

    # AI Coding Environment runs: the coding task whose worktree this run edits.
    code_task = (
        await CodeRepository(session).get_task_by_run(run.id)
        if is_goal and run_config.get("mode") == "coding"
        else None
    )
    if code_task is not None and code_task.status in ("failed", "ready", "draft"):
        code_task.status, code_task.error = "running", None  # a retry/resume of the same run

    router = ModelRouter(settings)
    # Provider Management: the run owner's default model (if still
    # permitted) replaces the platform default; a step's explicit model
    # still wins. Their fallback chain, if set, replaces the platform one.
    from app.services.provider_settings_service import load_effective_preferences

    user_prefs = await load_effective_preferences(session, settings, run.user_id)
    default_model = user_prefs.default_model or settings.model_for_medium_complexity

    async def on_model_fallback(failed: str, next_model: str, code: str) -> None:
        # Graceful degradation is on the record: which model was skipped
        # (and why) and what served the call instead. Bounded so an
        # outage cannot grow the log without limit.
        if is_goal and sum(1 for d in decisions if d["kind"] == "model_fallback") < _MAX_FALLBACK_DECISIONS:
            decisions.append(decision("model_fallback", failed_model=failed, next_model=next_model, reason=code))

    llm = FallbackLLMClient(
        OpenRouterClient(settings),
        settings,
        on_fallback=on_model_fallback,
        fallback_override=user_prefs.fallback_models,
    )
    model_router = None
    # A chosen user default is an explicit preference: adaptive routing
    # only decides for users who left the choice to the platform.
    if is_goal and user_prefs.default_model is None and settings.model_routing_enabled and len(router.catalog()) > 1:
        # Routing only matters with several permitted models; then the
        # user's own review outcomes per model inform the quality score.
        model_router = AdaptiveModelRouter(
            settings, measured_quality=await AgentPerformanceService(session).model_quality(run.user_id)
        )
        await session.commit()  # end the read transaction
    # Goal runs use the separately configured critic (if any); stored
    # workflows keep reviewing on the primary provider and model.
    critic = CriticPanel(
        settings,
        llm,
        model=run_config.get("critic_model"),
        default_model=default_model,
        isolated=is_goal,
    )
    total = LLMUsage()
    # Spend of earlier attempts (planning, steps incl. failed ones, critics)
    # is already in the row; this attempt adds to it, so the budget is
    # cumulative across the run's whole life.
    base_tokens = int(run.total_tokens or 0)
    base_cost = Decimal(run.cost_usd or "0")
    memory_text = ""
    state = {"recorded": False}

    def spent() -> int:
        return base_tokens + total.total_tokens

    def usage_maps() -> dict:
        extra = [c.usage_by_model for c in critic.usage_clients]
        return _merge_usage(llm.usage_by_model, *extra)

    def spent_cost() -> Decimal:
        return base_cost + estimate_cost(settings, usage_maps())

    async def superseded() -> str | None:
        """Why this worker must stop: cancelled, taken over by a newer
        attempt, or asked to pause ('pause'). None = carry on."""
        current = await repo.control_state(run.id)
        await session.commit()  # end the read transaction; nothing pending
        if current is None or current[0] != RunStatus.running.value or current[1] != attempt:
            return "superseded"
        return "pause" if current[2] else None

    async def fence_tool_start() -> None:
        """Before each tool call: stop if the run was cancelled or taken
        over. A pause request is honoured at the next wave, as before."""
        async with db_lock:
            if await superseded() == "superseded":
                raise _Superseded()

    async def record_spend() -> str:
        """Records this attempt's usage once (quota / usage history) and
        returns the run's cumulative cost."""
        if state["recorded"] or not total.total_tokens:
            return f"{base_cost:.6f}"
        state["recorded"] = True
        try:
            async with session.begin_nested():
                record = await UsageService(session).record_usage(
                    user_id=run.user_id,
                    conversation_id=None,
                    message_id=None,
                    model_id=default_model,
                    agent_id=None,
                    input_tokens=total.input_tokens,
                    output_tokens=total.output_tokens,
                    total_tokens=total.total_tokens,
                    usage_by_model=usage_maps(),
                    source={"type": "workflow_run", "id": run.id},
                )
                return f"{base_cost + Decimal(record.cost_usd):.6f}"
        except Exception:
            logger.error("workflow_usage_record_failed", exc_info=True, extra={"run_id": run.id})
            return f"{spent_cost():.6f}"

    async def park(status: str, results_list: list, *, extra_config: dict | None = None, **fields) -> bool:
        """Ends this attempt in a parked state, saving the remaining time
        allowance so waiting for a human never burns the deadline."""
        left = budget.seconds_left()
        config = {
            **run_config,
            **(extra_config or {}),
            "seconds_left": int(max(left, 30)) if left is not None else None,
        }
        cost = await record_spend()
        return await repo.transition(
            run.id,
            status,
            expected=(RunStatus.running.value,),
            attempt=attempt,
            step_results=results_list,
            total_tokens=spent(),
            cost_usd=cost,
            decisions=decisions,
            config=config,
            **fields,
        )

    async def persist_decisions() -> None:
        await repo.save_progress(
            run.id,
            list(run.step_results or []),
            spent(),
            decisions,
            attempt=attempt,
            cost_usd=f"{spent_cost():.6f}",
        )
        await session.commit()

    # Project knowledge base: retrieved once per attempt for goal runs and
    # plain workflows alike, then shared by planner and every step.
    knowledge_text, knowledge_hits = await recall_project_knowledge(settings, run, project_id)
    if knowledge_hits and not any(d["kind"] == "project_knowledge_retrieved" for d in decisions):
        decisions.append(decision("project_knowledge_retrieved", project_id=project_id, chunks=knowledge_hits))
    if is_goal:
        memory_text, memory_hits = await recall_project_context(session, settings, run)
        if knowledge_text:
            # Flows into the planner context and each step preamble, and is
            # budgeted by fit_step_context alongside memory.
            memory_text = f"{memory_text}\n\n{knowledge_text}" if memory_text else knowledge_text
        if not (run.definition or {}).get("steps"):
            # Planning phase: decompose, delegate and persist the plan
            # once. A resumed attempt finds it and skips this block.
            try:
                if research is not None:
                    plan = await ResearchPlanner(
                        llm, model=settings.goal_planner_model or default_model
                    ).plan(
                        research.question,
                        depth=research.depth,
                        max_subquestions=settings.research_max_subquestions,
                        max_steps=settings.workflow_max_steps,
                        max_revisions=int((run.budget or {}).get("max_revisions", 0)),
                        context="\n".join(
                            part for part in (memory_text, run_config.get("update_context") or "") if part
                        ),
                    )
                    research.subquestions = plan.subquestions
                elif code_task is not None:
                    plan = await coding_plan(
                        session, code_task, run_config.get("kind", "change"),
                        int((run.budget or {}).get("max_revisions", 0)),
                    )
                else:
                    plan = await Planner(
                        llm, model=settings.goal_planner_model or default_model
                    ).plan(
                        run.goal or run.input,
                        [a for a in await catalog.list_usable(run.user_id) if agent_permitted(a.id)],
                        max_steps=settings.workflow_max_steps,
                        max_revisions=int((run.budget or {}).get("max_revisions", 0)),
                        context=memory_text,
                    )
            except AppError as exc:
                await repo.transition(
                    run.id,
                    RunStatus.failed.value,
                    expected=(RunStatus.running.value,),
                    attempt=attempt,
                    error=f"Planning failed: {exc.message}",
                    decisions=[*decisions, decision("plan_failed", error=exc.message)],
                )
                await NotificationService(session).notify(
                    run.user_id,
                    kind="workflow.failed",
                    title=f"{wf_name} failed",
                    body=f"Planning failed: {exc.message}",
                    resource_type="workflow_run",
                    resource_id=run.id,
                )
                await session.commit()
                return
            run.definition = plan.definition
            decisions.append(
                decision(
                    "plan",
                    rationale=plan.rationale,
                    steps=len(plan.definition["steps"]),
                    memory_hits=memory_hits,
                    tokens=plan.usage.total_tokens,
                )
            )
            for planned in plan.definition["steps"]:
                decisions.append(
                    decision(
                        "delegation",
                        step=planned["id"],
                        agent_id=planned["agent_id"],
                        reason=plan.agent_reasons.get(planned["id"], ""),
                        reviewed=planned.get("review") is not None,
                    )
                )
            total.input_tokens += plan.usage.input_tokens
            total.output_tokens += plan.usage.output_tokens
            total.total_tokens += plan.usage.total_tokens
            if not await repo.save_definition(
                run.id, plan.definition, expected=(RunStatus.running.value,), attempt=attempt
            ):
                await session.rollback()
                return  # cancelled or superseded while planning
            if run_config.get("require_plan_approval"):
                # Park for the owner's review: no worker waits for a human.
                approval_id = await issue_plan_approval(
                    session, settings, run, plan.definition, plan.rationale
                )
                decisions.append(decision("plan_awaiting_approval", approval_id=approval_id))
                await park(
                    RunStatus.planned.value,
                    [],
                    extra_config={"plan_approval_id": approval_id},
                )
                await session.commit()
                return
            await persist_decisions()

    steps: list[dict] = run.definition["steps"]
    graph_problem = dependency_graph_error(steps)
    if graph_problem:
        # Validated on the way in; re-checked here so a corrupted or
        # hand-edited snapshot fails with a reason instead of stalling.
        await repo.transition(
            run.id, RunStatus.failed.value, expected=(RunStatus.running.value,), attempt=attempt,
            error=f"Invalid plan: {graph_problem}",
            decisions=[*decisions, decision("plan_invalid", error=graph_problem)],
        )
        await session.commit()
        return
    denied_agents = sorted({step["agent_id"] for step in steps if not agent_permitted(step["agent_id"])})
    if denied_agents:
        problem = "Agent(s) not permitted by your organization's policy: " + ", ".join(denied_agents)
        await repo.transition(
            run.id, RunStatus.failed.value, expected=(RunStatus.running.value,), attempt=attempt,
            error=problem,
            decisions=[*decisions, decision("agent_not_permitted", agents=denied_agents)],
        )
        await session.commit()
        return
    agents = {step["id"]: await catalog.resolve(step["agent_id"], run.user_id) for step in steps}
    await session.commit()

    context = ToolContext(
        user_id=run.user_id, project_id=project_id, code_task_id=code_task.id if code_task is not None else None,
        browser_scope=f"wfrun:{run.id}",
    )
    semaphore = asyncio.Semaphore(settings.workflow_max_parallel_steps)
    db_lock = asyncio.Lock()

    results: dict[str, dict] = {
        step["id"]: {
            "id": step["id"],
            "name": step.get("name") or step["id"],
            "agent_id": step["agent_id"],
            "status": "pending",
            "output": None,
            "error": None,
            "tokens": 0,
            "latency_ms": None,
        }
        for step in steps
    }
    outputs: dict[str, str] = {}

    # Resume: keep every step that already completed. Their tokens/cost
    # are already part of the run's totals (the base), so they are not
    # counted again.
    interrupted: list[str] = []
    exhausted: list[str] = []
    for prior in run.step_results or []:
        step_id = prior.get("id")
        if step_id not in results:
            continue
        if prior.get("status") == "completed" and prior.get("output") is not None:
            results[step_id] = {**results[step_id], **prior}
            outputs[step_id] = prior["output"]
        elif prior.get("status") == "running":
            # Mid-execution when its worker died: it runs again
            # (at-least-once), on the record, a bounded number of times.
            recoveries = int(prior.get("recoveries") or 0) + 1
            results[step_id]["recoveries"] = recoveries
            results[step_id]["tokens"] = int(prior.get("tokens") or 0)
            interrupted.append(step_id)
            if recoveries > settings.workflow_step_max_recoveries:
                exhausted.append(step_id)
        elif prior.get("recoveries"):
            results[step_id]["recoveries"] = int(prior["recoveries"])
    if recovering or interrupted:
        decisions.append(
            decision(
                "recovered",
                attempt=attempt,
                interrupted=interrupted,
                reused_steps=sorted(outputs),
                exhausted=exhausted,
            )
        )
        logger.warning(
            "workflow_run_recovered",
            extra={"run_id": run.id, "attempt": attempt, "interrupted": interrupted},
        )
    if outputs:
        logger.info(
            "workflow_run_resumed",
            extra={"run_id": run.id, "reused_steps": len(outputs), "total_steps": len(steps)},
        )
        if is_goal:
            decisions.append(
                decision("resume", reused_steps=sorted(outputs), total_steps=len(steps))
            )

    async def persist() -> None:
        async with db_lock:
            await repo.save_progress(
                run.id,
                [results[step["id"]] for step in steps],
                spent(),
                decisions,
                attempt=attempt,
                cost_usd=f"{spent_cost():.6f}",
            )
            await session.commit()

    def add_usage(usage: LLMUsage, result: dict) -> None:
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.total_tokens += usage.total_tokens
        result["tokens"] += usage.total_tokens

    # Side-effecting tool calls of this run are recorded durably, keyed per
    # step and scoped to the run, its owner and this attempt's fencing token
    # (app/tools/idempotency.py): a recovered, retried or re-dispatched step
    # gets completed operations' stored results instead of repeating them.
    operation_scope = OperationScope(user_id=run.user_id, attempt=attempt, workflow_run_id=run.id)

    def make_agent(agent_def, step_name: str, ledger: OperationLedger) -> BaseAgent:
        return BaseAgent(
            llm,
            system_prompt=agent_def.system_prompt,
            allowed_tool_ids=agent_def.allowed_tool_ids,
            tool_context=dataclasses.replace(
                context, agent_id=getattr(agent_def, "id", None), operations=ledger
            ),
            approval_gate=WorkflowApprovalGate(
                run.id, run.user_id, f"Workflow '{wf_name}', step '{step_name}'"
            ),
        )

    async def execute(step: dict) -> None:
        result = results[step["id"]]
        when = step.get("when")
        if when and not eval_condition(when, run.input, outputs, None):
            # Branch not taken: dependants proceed with an empty output.
            result["status"] = "skipped"
            result["skip_reason"] = "condition not met"
            outputs[step["id"]] = ""
            await persist()
            return
        async with semaphore:
            result["status"] = "running"
            await persist()
            started = time.monotonic()
            agent_def = agents[step["id"]]
            model = step.get("model")
            if not (model and router.is_allowed_model(model)):
                model = default_model
                if model_router is not None:
                    route = model_router.choose(
                        task_type=task_type_for_agent(step["agent_id"]),
                        complexity=ComplexityLevel.high if step.get("review") else ComplexityLevel.medium,
                    )
                    model = route.model
                    if route.routed:
                        decisions.append(
                            decision(
                                "routing", step=step["id"], model=route.model,
                                reason=route.reason, scores=route.scores,
                            )
                        )
            result["model"] = model
            ledger = OperationLedger(operation_scope, step["id"])
            agent = make_agent(agent_def, result["name"], ledger)
            review_spec = step.get("review")
            max_revisions = int(review_spec["max_revisions"]) if review_spec else 0
            render_outputs, step_memory = outputs, memory_text
            if is_goal:
                # Context engineering: fit memory + upstream outputs into
                # the step's token budget (compressing the least relevant
                # material, on the record) instead of passing it all through.
                fitted = fit_step_context(
                    budget_tokens=settings.goal_step_context_max_tokens,
                    instruction=step["prompt"],
                    goal=run.goal or run.input,
                    memory=memory_text,
                    upstream={d: outputs[d] for d in step.get("depends_on", []) if d in outputs},
                    chars_per_token=settings.chars_per_token_estimate,
                )
                if fitted.compressed:
                    render_outputs, step_memory = {**outputs, **fitted.upstream}, fitted.memory
                    result["context"] = {"tokens": fitted.tokens, "compressed": fitted.compressed}
                    decisions.append(
                        decision("context_compressed", step=step["id"], sections=fitted.compressed, tokens=fitted.tokens)
                    )
            base_prompt = render_prompt(step["prompt"], run.input, render_outputs)
            if is_goal:
                base_prompt = (
                    build_step_preamble(run.goal or run.input, steps, results, step["id"], step_memory)
                    + base_prompt
                )
            elif knowledge_text and "<project_knowledge>" not in base_prompt:
                base_prompt = f"{knowledge_text}\n\n--- Your task ---\n{base_prompt}"
            prompt = base_prompt
            revisions = 0
            redelegated = False
            while True:  # one pass per delegation (at most one re-delegation)
                try:
                    while True:
                        recorder = _EvidenceRecorder(fence_tool_start)
                        call = agent.respond_with_tools(
                            [{"role": "user", "content": prompt}],
                            _TOOL_REGISTRY,
                            model=model,
                            on_tool_call=recorder,
                        )
                        left = budget.seconds_left()
                        try:
                            reply, usage = await (
                                asyncio.wait_for(call, timeout=max(left, 1.0)) if left is not None else call
                            )
                        except asyncio.TimeoutError:
                            raise _Deadline("Deadline reached while the step was running")
                        add_usage(usage, result)
                        reply = reply[:_STEP_OUTPUT_MAX_CHARS]
                        result["evidence"] = _evidence_digest(recorder.items)
                        if research is not None:
                            async with db_lock:
                                await ingest_tool_evidence(
                                    session, settings, research, step["id"], recorder.items
                                )
                                await session.commit()
                        if not review_spec:
                            break
                        task = (
                            f"{base_prompt}\n\nAcceptance criteria: "
                            f"{review_spec.get('criteria') or 'The answer is correct, complete and relevant.'}"
                        )
                        outcome = await critic.review(
                            task=task, draft=reply, tool_evidence=recorder.items
                        )
                        verdict = outcome.verdict
                        add_usage(outcome.usage, result)
                        provenance = (
                            {
                                "critic": outcome.source,
                                **({"critic_model": outcome.model} if outcome.model else {}),
                                **({"note": outcome.note} if outcome.note else {}),
                            }
                            if is_goal
                            else {}
                        )
                        entry = {
                            "step": step["id"],
                            "round": revisions + 1,
                            "tool_calls": len(recorder.items),
                            **provenance,
                        }
                        if verdict is None:
                            decisions.append(decision("review", outcome="skipped", **entry))
                            result["review"] = {"outcome": "skipped", "rounds": revisions + 1, **provenance}
                            break
                        if verdict.passed:
                            decisions.append(decision("review", outcome="passed", **entry))
                            result["review"] = {"outcome": "passed", "rounds": revisions + 1, **provenance}
                            break
                        decisions.append(
                            decision("review", outcome="rejected", feedback=verdict.feedback[:500], **entry)
                        )
                        result["review"] = {
                            "outcome": "rejected",
                            "rounds": revisions + 1,
                            "feedback": verdict.feedback[:500],
                            **provenance,
                        }
                        stop = budget.stop_reason(spent(), spent_cost())
                        if revisions >= max_revisions or stop:
                            raise _Rejected(
                                f"Rejected by reviewer: {verdict.feedback[:300]}"
                                + (f" ({stop}; no further revision)" if stop and revisions < max_revisions else "")
                            )
                        revisions += 1
                        result["revisions"] = revisions
                        await persist()
                        prompt = _revision_prompt(base_prompt, reply, verdict.feedback[:1500])
                except (_Deadline, _Rejected) as exc:
                    fallback_agent = settings.goal_fallback_agent_id
                    if (
                        isinstance(exc, _Rejected)
                        and is_goal
                        and not redelegated
                        and step["agent_id"] != fallback_agent
                        and agent_permitted(fallback_agent)
                        and not budget.stop_reason(spent(), spent_cost())
                    ):
                        # The specialist's revision budget is spent and the
                        # reviewer still rejects: give the step to the
                        # general agent once, with the reviewer's feedback and
                        # a fresh (bounded) revision allowance.
                        redelegated = True
                        feedback = ((result.get("review") or {}).get("feedback")) or str(exc)
                        agent_def = await catalog.resolve(fallback_agent, run.user_id)
                        agent = make_agent(agent_def, result["name"], ledger)
                        decisions.append(
                            decision(
                                "redelegation", step=step["id"], from_agent=result["agent_id"],
                                to_agent=fallback_agent, error=str(exc)[:300], cause="review_rejected",
                            )
                        )
                        result["agent_id"] = fallback_agent
                        revisions = 0
                        prompt = _revision_prompt(base_prompt, reply, feedback[:1500])
                        continue
                    result["status"] = "failed"
                    result["error"] = str(exc)
                    break
                except ProviderError as exc:
                    if result.get("attempts", 0) < int(step.get("retries") or 0) and not budget.stop_reason(
                        spent(), spent_cost()
                    ):
                        result["attempts"] = result.get("attempts", 0) + 1
                        result["error"] = exc.message[:300]
                        decisions.append(
                            decision(
                                "step_retry", step=step["id"], attempt=result["attempts"],
                                error=exc.message[:300],
                            )
                        )
                        await persist()
                        await asyncio.sleep(min(2 ** result["attempts"], 8))
                        # The same prompt runs again: its tool calls map onto
                        # the keys of the failed pass (completed ones replay).
                        ledger.restart()
                        continue
                    fallback_agent = settings.goal_fallback_agent_id
                    if (
                        is_goal
                        and not redelegated
                        and step["agent_id"] != fallback_agent
                        and agent_permitted(fallback_agent)
                        and "revisions" not in result
                    ):
                        # The specialist could not do it (provider/tool
                        # failure): hand the step to the general agent once,
                        # on the record, instead of failing the whole goal.
                        redelegated = True
                        agent_def = await catalog.resolve(fallback_agent, run.user_id)
                        agent = make_agent(agent_def, result["name"], ledger)
                        ledger.restart()
                        decisions.append(
                            decision(
                                "redelegation",
                                step=step["id"],
                                from_agent=result["agent_id"],
                                to_agent=fallback_agent,
                                error=exc.message[:300],
                            )
                        )
                        result["agent_id"] = fallback_agent
                        prompt = base_prompt
                        continue
                    result["status"] = "failed"
                    result["error"] = exc.message
                    break
                else:
                    loop_spec = step.get("loop")
                    if loop_spec:
                        iterations = result.get("iterations", 1)
                        result["iterations"] = iterations
                        if (
                            not eval_condition(loop_spec["until"], run.input, outputs, reply)
                            and iterations < int(loop_spec["max_iterations"])
                            and not budget.stop_reason(spent(), spent_cost())
                        ):
                            result["iterations"] = iterations + 1
                            prompt = _loop_prompt(base_prompt, reply)
                            await persist()
                            continue
                        if not eval_condition(loop_spec["until"], run.input, outputs, reply):
                            result["loop_exhausted"] = True
                    outputs[step["id"]] = reply
                    result["error"] = None
                    result["status"] = "completed"
                    result["output"] = reply
                    break
            result["latency_ms"] = int((time.monotonic() - started) * 1000)
            if ledger.replayed:
                result["replayed_operations"] = len(ledger.replayed)
                decisions.append(decision(
                    "operations_replayed", step=step["id"],
                    operations=[o["operation_id"] for o in ledger.replayed][:20],
                    tools=sorted({o["tool_id"] for o in ledger.replayed}),
                ))
            if ledger.uncertain:
                result["uncertain_operations"] = [o["operation_id"] for o in ledger.uncertain][:20]
                decisions.append(decision(
                    "operation_uncertain", step=step["id"],
                    operations=[o["operation_id"] for o in ledger.uncertain][:20],
                    tools=sorted({o["tool_id"] for o in ledger.uncertain}),
                ))
            if (
                result["status"] == "failed"
                and step.get("on_error") == "continue"
                and "Deadline reached" not in (result["error"] or "")
            ):
                # Error handling: carry on; dependants see an empty output.
                result["continued"] = True
                outputs[step["id"]] = ""
            await persist()

    verify_enabled = settings.goal_verification_enabled and run_config.get("verify_output") is not False

    async def verify_output(output: str) -> tuple[str, str | None]:
        """Evidence-based completion gate for a goal run: the output is
        checked against the goal's requirements (see app/agents/verifier.py).
        Unmet requirements trigger a bounded remediation by the general
        agent; what is still unmet after that fails the run with an explicit
        report. Returns (possibly improved output, failure message | None)."""
        verifier = RequirementsVerifier(critic.client, model=critic.model)
        extra_evidence: list[dict] = []
        rounds = 0
        while True:
            digests = [e for r in results.values() for e in (r.get("evidence") or [])] + extra_evidence
            report = await verifier.verify(run.goal or run.input, output, digests)
            if report is None:
                decisions.append(decision("verification", outcome="skipped", reason=verifier.last_failure or "error"))
                return output, None
            total.input_tokens += report.usage.input_tokens
            total.output_tokens += report.usage.output_tokens
            total.total_tokens += report.usage.total_tokens
            entry = {"round": rounds + 1, "requirements": report.requirements}
            if report.passed:
                decisions.append(decision("verification", outcome="passed", **entry))
                return output, None
            summary = (
                f"Verification failed: {len(report.unmet)} of {len(report.requirements)} "
                f"requirement(s) not met:\n{report.feedback()}"
            )
            stop = budget.stop_reason(spent(), spent_cost())
            if not agent_permitted(settings.goal_fallback_agent_id):
                # Remediation runs the fallback agent; the policy forbids it.
                stop = stop or "agent_not_permitted"
            if rounds >= settings.goal_verification_max_rounds or stop:
                decisions.append(
                    decision("verification", outcome="failed", unmet=len(report.unmet), stopped=stop, **entry)
                )
                return output, summary[:2000]
            decisions.append(decision("verification", outcome="unmet", unmet=len(report.unmet), **entry))
            rounds += 1
            recorder = _EvidenceRecorder(fence_tool_start)
            agent = make_agent(
                await catalog.resolve(settings.goal_fallback_agent_id, run.user_id), "Verification",
                OperationLedger(operation_scope, f"verification:{rounds}"),
            )
            prompt = (
                f"<goal>\n{run.goal or run.input}\n</goal>\n"
                f"<current_output>\n{output[:6000]}\n</current_output>\n"
                f"An independent verifier found these requirements unmet:\n{report.feedback()}\n"
                "Produce a corrected, COMPLETE final answer that satisfies every requirement. "
                "Use tools where an action is required; do not claim actions you did not perform."
            )
            left = budget.seconds_left()
            try:
                call = agent.respond_with_tools(
                    [{"role": "user", "content": prompt}], _TOOL_REGISTRY, model=default_model, on_tool_call=recorder
                )
                reply, usage = await (
                    asyncio.wait_for(call, timeout=max(left, 1.0)) if left is not None else call
                )
            except (ProviderError, asyncio.TimeoutError) as exc:
                decisions.append(decision("verification", outcome="remediation_failed", error=str(exc)[:300]))
                return output, summary[:2000]
            total.input_tokens += usage.input_tokens
            total.output_tokens += usage.output_tokens
            total.total_tokens += usage.total_tokens
            extra_evidence += _evidence_digest(recorder.items)
            output = reply[:_STEP_OUTPUT_MAX_CHARS]

    pending = {step["id"]: step for step in steps if step["id"] not in outputs}
    failed_step: dict | None = None
    stop_reason: str | None = None
    parked: str | None = None
    awaiting_ids: list[str] = []
    by_id = {step["id"]: step for step in steps}
    for step_id in exhausted:
        # Interrupted more often than allowed: fail it instead of re-running
        # a step that keeps taking its worker down.
        result = results[step_id]
        result["status"] = "failed"
        result["error"] = (
            f"Interrupted {result['recoveries']} time(s) by worker failures while running; "
            "not re-run again"
        )
        del pending[step_id]
        if by_id[step_id].get("on_error") == "continue":
            result["continued"] = True
            outputs[step_id] = ""
        elif failed_step is None:
            failed_step = result

    # Human checkpoints: {step_id: approval_id} carried in the run config.
    step_approvals: dict = dict(run_config.get("step_approvals") or {})
    approval_repo = ApprovalRepository(session)

    async def approval_state(step_id: str) -> str | None:
        approval_id = step_approvals.get(step_id)
        if approval_id is None:
            return None
        found = await approval_repo.get_status(int(approval_id))
        return found[0] if found else None

    while pending and failed_step is None:
        control = await superseded()
        if control == "superseded":
            # Cancelled, or a newer attempt owns the run: touch nothing.
            logger.info("workflow_run_worker_superseded", extra={"run_id": run.id, "attempt": attempt})
            return
        if control == "pause":
            parked = RunStatus.paused.value
            decisions.append(decision("paused", by="user", completed=sorted(outputs)))
            break
        if is_goal and budget.active:
            stop_reason = budget.stop_reason(spent(), spent_cost())
            if stop_reason is None:
                try:
                    await QuotaService(session, settings).ensure_within_quota(run.user_id)
                except QuotaExceededError as exc:
                    stop_reason = f"Usage quota exceeded: {exc.message}"
            if stop_reason:
                decisions.append(decision("budget_stop", reason=stop_reason, tokens=spent()))
                break
        ready = [
            step
            for step in pending.values()
            if all(dep in outputs for dep in step.get("depends_on", []))
        ]
        if not ready:  # unreachable for a validated DAG; never spin
            break
        awaiting: list[dict] = []
        rejected: list[dict] = []
        runnable: list[dict] = []
        for step in ready:
            if not step.get("requires_approval") or results[step["id"]].get("approval") == "approved":
                runnable.append(step)
                continue
            state_ = await approval_state(step["id"])
            if state_ == "approved":
                results[step["id"]]["approval"] = "approved"
                decisions.append(decision("step_approved", step=step["id"], approval_id=step_approvals[step["id"]]))
                runnable.append(step)
            elif state_ == "rejected":
                rejected.append(step)
            else:  # never asked, or the request expired: ask (again)
                awaiting.append(step)
        await session.commit()  # end the read transaction
        for step in rejected:
            del pending[step["id"]]
            result = results[step["id"]]
            result["status"], result["approval"] = "failed", "rejected"
            result["error"] = "Rejected by the owner at its approval checkpoint"
            step_approvals.pop(step["id"], None)  # a retry asks again
            decisions.append(decision("step_rejected", step=step["id"]))
            if step.get("on_error") == "continue":
                result["continued"] = True
                outputs[step["id"]] = ""
            elif failed_step is None:
                failed_step = result
        if failed_step is not None:
            break
        if not runnable:
            if not awaiting:
                continue  # only rejected-and-continued steps this wave
            # Everything that can run now waits for a human: park. Steps
            # already completed keep their output; nothing is re-run.
            for step in awaiting:
                step_approvals[step["id"]] = await issue_step_approval(
                    session, settings, run, step, wf_name=wf_name
                )
                results[step["id"]]["approval"] = "pending"
                decisions.append(
                    decision("step_awaiting_approval", step=step["id"], approval_id=step_approvals[step["id"]])
                )
            run_config["step_approvals"] = step_approvals
            parked = RunStatus.paused.value
            awaiting_ids = [step["id"] for step in awaiting]
            break
        for step in runnable:
            del pending[step["id"]]
        outcomes = await asyncio.gather(*(execute(step) for step in runnable), return_exceptions=True)
        # Every parallel step has settled before a fence stop or a crash is
        # acted on, so none keeps using the session in the background.
        for outcome in outcomes:
            if isinstance(outcome, _Superseded):
                raise outcome
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        failed_step = next(
            (
                results[s["id"]]
                for s in runnable
                if results[s["id"]]["status"] == "failed" and not results[s["id"]].get("continued")
            ),
            None,
        )
        decisions.append(
            decision(
                "checkpoint",
                completed=[s["id"] for s in runnable if results[s["id"]]["status"] == "completed"],
                failed=[s["id"] for s in runnable if results[s["id"]]["status"] == "failed"],
                done=sum(1 for r in results.values() if r["status"] == "completed"),
                total=len(steps),
            )
        )
        await persist()

    if parked is not None:
        # Steps that never started stay pending (not skipped): they run on resume.
        # ``awaiting_approval`` names the steps whose approval releases the
        # run (empty for a user pause); resume_run refuses while one of
        # them is still pending, so the checkpoint cannot be skipped.
        extra = {"step_approvals": step_approvals, "awaiting_approval": awaiting_ids}
        if await park(parked, [results[step["id"]] for step in steps], extra_config=extra):
            await session.commit()
        else:
            await session.rollback()
        return

    downstream: set[str] = set()
    if failed_step is not None:
        frontier = [failed_step["id"]]
        while frontier:
            current = frontier.pop()
            for step in steps:
                if current in step.get("depends_on", []) and step["id"] not in downstream:
                    downstream.add(step["id"])
                    frontier.append(step["id"])
    for step_id in pending:
        results[step_id]["status"] = "skipped"
        if failed_step is not None:
            results[step_id]["skip_reason"] = (
                f"upstream step '{failed_step['id']}' failed"
                if step_id in downstream
                else f"run stopped after step '{failed_step['id']}' failed"
            )
        elif stop_reason:
            results[step_id]["skip_reason"] = f"run stopped: {stop_reason}"

    step_results = [results[step["id"]] for step in steps]
    succeeded = failed_step is None and not pending
    output = final_output(steps, outputs) if succeeded else None
    finalize_error: str | None = None
    # Branches that failed and were carried past (on_error: continue).
    partial_failures = [s["id"] for s in steps if results[s["id"]]["status"] == "failed"]
    if succeeded and partial_failures and not (output or "").strip():
        # Every final branch failed: nothing was produced, so this is not a
        # success however many steps were allowed to fail.
        succeeded, output = False, None
        finalize_error = "No final step produced output; failed step(s): " + ", ".join(partial_failures)
    if is_goal and succeeded and research is not None:
        try:
            output, report_usage = await finalize_research(
                session,
                settings,
                research,
                [(results[s["id"]]["name"], outputs[s["id"]]) for s in steps if s["id"] in outputs],
                analyst_client=llm,
                analyst_model=settings.research_analyst_model or default_model,
                critic_client=critic.client,
                critic_model=critic.model,
            )
            total.input_tokens += report_usage.input_tokens
            total.output_tokens += report_usage.output_tokens
            total.total_tokens += report_usage.total_tokens
            decisions.append(decision("research_report", sources=await ResearchRepository(session).count_sources(research.id)))
        except ResearchError as exc:
            succeeded = False
            output = None
            finalize_error = f"Report generation failed: {exc.message}"
            decisions.append(decision("research_report_failed", error=exc.message[:300]))
    elif is_goal and succeeded and code_task is not None:
        review_usage, review_outcome = await finalize_code_task(session, settings, code_task, output or "", llm)
        total.input_tokens += review_usage.input_tokens
        total.output_tokens += review_usage.output_tokens
        total.total_tokens += review_usage.total_tokens
        decisions.append(decision("code_review", outcome=review_outcome))
    elif is_goal and succeeded:
        output = await _merge_branches(steps, results, outputs, output or "", run, critic, decisions, total, default_model)
        if verify_enabled:
            output, verification_error = await verify_output(output)
            if verification_error:
                # The unverified draft stays on the run for the owner to
                # read, but the run does not complete.
                succeeded, finalize_error = False, verification_error
    if failed_step:
        decisions.append(decision("step_failed", step=failed_step["id"], error=failed_step["error"]))
    if succeeded and partial_failures:
        decisions.append(decision("partial_completion", failed_steps=partial_failures))
    if is_goal:
        if succeeded and await remember_outcome(session, settings, run, output or ""):
            decisions.append(decision("memory_saved", project_id=run.project_id))
    cost_usd = await record_spend()
    run_error_text = (
        None
        if succeeded
        else finalize_error
        if finalize_error
        else f"Step '{failed_step['name']}' failed: {failed_step['error']}"
        if failed_step
        else f"Stopped: {stop_reason}" if stop_reason
        else "The workflow could not make progress"
    )
    changed = await repo.transition(
        run.id,
        RunStatus.completed.value if succeeded else RunStatus.failed.value,
        expected=(RunStatus.running.value,),
        attempt=attempt,
        step_results=step_results,
        total_tokens=spent(),
        cost_usd=cost_usd,
        output=output,
        error=run_error_text,
        decisions=decisions,
        # Approval ids stay on the record; nothing is awaited any more.
        # A rejected step's approval is dropped from the map so a retry asks again.
        **(
            {"config": {**run_config, "step_approvals": step_approvals, "awaiting_approval": []}}
            if run_config.get("step_approvals") is not None
            else {}
        ),
    )
    if changed and code_task is not None:
        settle_code_task(
            code_task, succeeded,
            finalize_error or (f"Step '{failed_step['name']}' failed: {failed_step['error']}" if failed_step else stop_reason),
        )
    if changed:
        if is_goal and succeeded and settings.enable_long_term_memory:
            # Learn from the finished run in the background (facts,
            # decisions, entities); the user's auto-extract switch is
            # checked by the job. Same transaction as the completion.
            from app.services.memory_intelligence_service import MEMORY_INGEST_JOB

            await JobRepository(session).enqueue(
                MEMORY_INGEST_JOB, {"source_type": "goal_run", "source_id": run.id}, run.user_id
            )
        await ApprovalRepository(session).expire_for_workflow_run(run.id)
        if is_goal:
            # A milestone of an autonomous project: let the project move on.
            await advance_for_run(session, run)
        if not is_goal:
            await WorkflowService(session).start_chained(
                run, "completed" if succeeded else "failed",
                (output if succeeded else run_error_text) or "",
            )
        await NotificationService(session).notify(
            run.user_id,
            kind="workflow.completed" if succeeded else "workflow.failed",
            title=f"{wf_name} {'completed' if succeeded else 'failed'}",
            body=(
                f"Completed without {len(partial_failures)} failed step(s): {', '.join(partial_failures)}"
                if succeeded and partial_failures
                else ""
                if succeeded
                else (failed_step or {}).get("error") or stop_reason or (finalize_error or "")[:500]
            ),
            resource_type="workflow_run",
            resource_id=run.id,
        )
    await session.commit()


async def _merge_branches(steps, results, outputs, concatenated, run, critic, decisions, total, default_model) -> str:
    """Several independent final branches are merged by an evidence-based
    review rather than glued together; the plain concatenation is the
    fallback if the merge cannot run."""
    depended_on = {dep for step in steps for dep in step.get("depends_on", [])}
    # Definition order (deterministic); a failed branch carried past with an
    # empty output is not a result to merge.
    sinks = [s for s in steps if s["id"] not in depended_on and outputs.get(s["id"])]
    if len(sinks) < 2:
        return concatenated
    merged = await Merger(critic.client, model=critic.model).merge(
        run.goal or run.input,
        [
            {
                "id": s["id"],
                "name": results[s["id"]]["name"],
                "agent_id": results[s["id"]]["agent_id"],
                "output": outputs[s["id"]],
                "evidence": results[s["id"]].get("evidence"),
            }
            for s in sinks
        ],
    )
    if merged is None:
        decisions.append(decision("merge", outcome="skipped", branches=[s["id"] for s in sinks]))
        return concatenated
    total.input_tokens += merged.usage.input_tokens
    total.output_tokens += merged.usage.output_tokens
    total.total_tokens += merged.usage.total_tokens
    decisions.append(
        decision(
            "merge",
            outcome="merged",
            branches=[s["id"] for s in sinks],
            conflicts=merged.conflicts,
            unresolved=sum(1 for c in merged.conflicts if c["basis"] != "evidence"),
        )
    )
    return merged.output


async def _on_failure(session, job, status: str, error: str) -> None:
    repo = WorkflowRepository(session)
    run_id = job.payload.get("run_id")
    run = await repo.get_run(run_id) if isinstance(run_id, int) else None
    if run is None:
        return
    payload_attempt = job.payload.get("attempt")
    changed = await repo.transition(
        run.id,
        RunStatus.cancelled.value if status == "cancelled" else RunStatus.failed.value,
        expected=OPEN_RUN_STATUSES,
        # A superseded job's failure/cancellation must not touch the run's
        # newer attempt.
        attempt=int(payload_attempt) if payload_attempt is not None else None,
        error=error,
        # Nothing is executing any more: no step may stay shown as running.
        step_results=end_open_steps(run.step_results, "interrupted"),
        decisions=[*(run.decisions or []), decision("job_ended", status=status, error=error[:300])],
    )
    await ApprovalRepository(session).expire_for_workflow_run(run.id)
    if changed:
        await advance_for_run(session, run)
    if changed and status != "cancelled":
        await NotificationService(session).notify(
            run.user_id,
            kind="workflow.failed",
            title="Workflow run failed",
            body=error,
            resource_type="workflow_run",
            resource_id=run.id,
        )


register_job_handler(
    WORKFLOW_RUN_JOB,
    JobHandler(
        run=_run,
        on_failure=_on_failure,
        timeout_seconds=lambda: get_settings().workflow_run_timeout_seconds,
        resumable=True,
    ),
)
