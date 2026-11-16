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
* All steps share one provider client, so model fallback applies and
  the run's usage is recorded once, costed per model actually used.
"""
import asyncio
import re
import time
from decimal import Decimal

from sqlalchemy import update

from app.agents.base_agent import BaseAgent
from app.agents.model_router import ModelRouter
from app.agents.planner import Planner
from app.agents.reviewer import Reviewer
from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.exceptions import AppError, ProviderError, QuotaExceededError
from app.core.logging import get_logger
from app.domain.workflows.models import OPEN_RUN_STATUSES, RunStatus, WorkflowRun
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.schemas.review import ToolEvidence
from app.services.notification_service import NotificationService
from app.services.quota_service import QuotaService
from app.services.usage_service import UsageService
from app.services.workflow_service import WORKFLOW_RUN_JOB
from app.tools.base import ToolContext
from app.tools.registry import ToolRegistry
from app.workers.approval_gate import WorkflowApprovalGate
from app.workers.goal_support import (
    RunBudget,
    build_step_preamble,
    decision,
    recall_project_context,
    remember_outcome,
)
from app.workers.jobs import JobHandler, register_job_handler

logger = get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_STEP_OUTPUT_MAX_CHARS = 20_000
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
    sinks = [step for step in steps if step["id"] not in depended_on and step["id"] in outputs]
    if len(sinks) == 1:
        return outputs[sinks[0]["id"]]
    return "\n\n".join(
        f"## {step.get('name') or step['id']}\n{outputs[step['id']]}" for step in sinks
    )


def _revision_prompt(prompt: str, previous: str, feedback: str) -> str:
    return (
        f"{prompt}\n\n--- An independent reviewer rejected your previous attempt ---\n"
        f"<reviewer_feedback>\n{feedback}\n</reviewer_feedback>\n"
        f"<previous_attempt>\n{previous[:3000]}\n</previous_attempt>\n"
        "Produce a corrected, complete answer that addresses the feedback."
    )


class _EvidenceRecorder:
    """on_tool_call callback collecting the platform's own tool-call
    record, which the critic uses as authoritative evidence."""

    def __init__(self) -> None:
        self.items: list[ToolEvidence] = []

    async def __call__(self, tool_id, arguments, output, succeeded) -> None:
        self.items.append(
            ToolEvidence(
                tool_id=tool_id,
                arguments=arguments if isinstance(arguments, dict) else {},
                output=output if isinstance(output, str) else "",
                succeeded=bool(succeeded),
            )
        )


async def _run(session, job) -> None:
    settings = get_settings()
    repo = WorkflowRepository(session)
    run_id = job.payload.get("run_id")
    run = await repo.get_run(run_id) if isinstance(run_id, int) else None
    if run is None or run.status not in OPEN_RUN_STATUSES:
        return
    if run.status == RunStatus.queued.value:
        if not await repo.transition(
            run.id, RunStatus.running.value, expected=(RunStatus.queued.value,)
        ):
            await session.rollback()
            return
    # else: 'running' -- a previous attempt's worker died; resume below.
    await session.commit()

    from app.domain.workflows.models import Workflow

    is_goal = run.trigger == "goal"
    workflow = await session.get(Workflow, run.workflow_id) if run.workflow_id else None
    project_id = workflow.project_id if workflow is not None else run.project_id
    wf_name = (
        workflow.name
        if workflow is not None
        else f"Goal run #{run.id}" if is_goal else f"#{run.workflow_id}"
    )
    budget = RunBudget.from_run(run)
    decisions: list[dict] = list(run.decisions or [])
    # Requests left by a previous attempt (its worker died) are moot.
    await ApprovalRepository(session).expire_for_workflow_run(run.id)
    catalog = AgentCatalogService(session, settings)

    router = ModelRouter(settings)
    default_model = settings.model_for_medium_complexity
    llm = FallbackLLMClient(OpenRouterClient(settings), settings)
    total = LLMUsage()
    # Tokens already paid for by earlier attempts (planning, completed steps).
    base_tokens = sum(int(d.get("tokens") or 0) for d in decisions if d.get("kind") == "plan")
    base_cost = Decimal(run.cost_usd or "0")
    memory_text = ""

    async def persist_decisions() -> None:
        await repo.save_progress(
            run.id, list(run.step_results or []), base_tokens + total.total_tokens, decisions
        )
        await session.commit()

    if is_goal:
        memory_text, memory_hits = await recall_project_context(session, settings, run)
        if not (run.definition or {}).get("steps"):
            # Planning phase: decompose, delegate and persist the plan
            # once. A resumed attempt finds it and skips this block.
            try:
                plan = await Planner(llm, model=default_model).plan(
                    run.goal or run.input,
                    await catalog.list_usable(run.user_id),
                    max_steps=settings.workflow_max_steps,
                    max_revisions=int((run.budget or {}).get("max_revisions", 0)),
                    context=memory_text,
                )
            except AppError as exc:
                await repo.transition(
                    run.id,
                    RunStatus.failed.value,
                    expected=(RunStatus.running.value,),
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
            await session.execute(
                update(WorkflowRun).where(WorkflowRun.id == run.id).values(definition=plan.definition)
            )
            await persist_decisions()

    steps: list[dict] = run.definition["steps"]
    agents = {step["id"]: await catalog.resolve(step["agent_id"], run.user_id) for step in steps}
    await session.commit()

    context = ToolContext(user_id=run.user_id, project_id=project_id)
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

    # Resume: keep every step that already completed. Tokens/cost of those
    # steps are already part of the run's totals (carried as the base).
    for prior in run.step_results or []:
        step_id = prior.get("id")
        if step_id in results and prior.get("status") == "completed" and prior.get("output") is not None:
            results[step_id] = {**results[step_id], **prior}
            outputs[step_id] = prior["output"]
            base_tokens += int(prior.get("tokens") or 0)
    if outputs:
        logger.info(
            "workflow_run_resumed",
            extra={"run_id": run.id, "reused_steps": len(outputs), "total_steps": len(steps)},
        )
        if is_goal:
            decisions.append(
                decision("resume", reused_steps=sorted(outputs), total_steps=len(steps))
            )

    def spent() -> int:
        return base_tokens + total.total_tokens

    async def persist() -> None:
        async with db_lock:
            await repo.save_progress(
                run.id,
                [results[step["id"]] for step in steps],
                spent(),
                decisions if is_goal else None,
            )
            await session.commit()

    def add_usage(usage: LLMUsage, result: dict) -> None:
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.total_tokens += usage.total_tokens
        result["tokens"] += usage.total_tokens

    async def execute(step: dict) -> None:
        result = results[step["id"]]
        async with semaphore:
            result["status"] = "running"
            await persist()
            started = time.monotonic()
            agent_def = agents[step["id"]]
            model = step.get("model")
            if not (model and router.is_allowed_model(model)):
                model = default_model
            agent = BaseAgent(
                llm,
                system_prompt=agent_def.system_prompt,
                allowed_tool_ids=agent_def.allowed_tool_ids,
                tool_context=context,
                approval_gate=WorkflowApprovalGate(
                    run.id, run.user_id, f"Workflow '{wf_name}', step '{results[step['id']]['name']}'"
                ),
            )
            review_spec = step.get("review")
            max_revisions = int(review_spec["max_revisions"]) if review_spec else 0
            base_prompt = render_prompt(step["prompt"], run.input, outputs)
            if is_goal:
                base_prompt = (
                    build_step_preamble(run.goal or run.input, steps, results, step["id"], memory_text)
                    + base_prompt
                )
            prompt = base_prompt
            revisions = 0
            try:
                while True:
                    recorder = _EvidenceRecorder()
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
                        raise ProviderError("Deadline reached while the step was running")
                    add_usage(usage, result)
                    reply = reply[:_STEP_OUTPUT_MAX_CHARS]
                    if not review_spec:
                        break
                    critic = Reviewer(llm)
                    verdict = await critic.review(
                        task=(
                            f"{base_prompt}\n\nAcceptance criteria: "
                            f"{review_spec.get('criteria') or 'The answer is correct, complete and relevant.'}"
                        ),
                        draft=reply,
                        tool_evidence=recorder.items,
                    )
                    add_usage(critic.last_usage, result)
                    entry = {"step": step["id"], "round": revisions + 1, "tool_calls": len(recorder.items)}
                    if verdict is None:
                        decisions.append(decision("review", outcome="skipped", **entry))
                        result["review"] = {"outcome": "skipped", "rounds": revisions + 1}
                        break
                    if verdict.passed:
                        decisions.append(decision("review", outcome="passed", **entry))
                        result["review"] = {"outcome": "passed", "rounds": revisions + 1}
                        break
                    decisions.append(
                        decision("review", outcome="rejected", feedback=verdict.feedback[:500], **entry)
                    )
                    result["review"] = {
                        "outcome": "rejected",
                        "rounds": revisions + 1,
                        "feedback": verdict.feedback[:500],
                    }
                    stop = budget.stop_reason(spent())
                    if revisions >= max_revisions or stop:
                        raise ProviderError(
                            f"Rejected by reviewer: {verdict.feedback[:300]}"
                            + (f" ({stop}; no further revision)" if stop and revisions < max_revisions else "")
                        )
                    revisions += 1
                    result["revisions"] = revisions
                    await persist()
                    prompt = _revision_prompt(base_prompt, reply, verdict.feedback[:1500])
            except ProviderError as exc:
                result["status"] = "failed"
                result["error"] = exc.message
            else:
                outputs[step["id"]] = reply
                result["status"] = "completed"
                result["output"] = reply
            result["latency_ms"] = int((time.monotonic() - started) * 1000)
            await persist()

    pending = {step["id"]: step for step in steps if step["id"] not in outputs}
    failed_step: dict | None = None
    stop_reason: str | None = None
    while pending and failed_step is None:
        if is_goal and budget.active:
            stop_reason = budget.stop_reason(spent())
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
            if all(results[dep]["status"] == "completed" for dep in step.get("depends_on", []))
        ]
        if not ready:  # unreachable for a validated DAG; never spin
            break
        for step in ready:
            del pending[step["id"]]
        await asyncio.gather(*(execute(step) for step in ready))
        failed_step = next(
            (results[s["id"]] for s in ready if results[s["id"]]["status"] == "failed"), None
        )

    for step_id in pending:
        results[step_id]["status"] = "skipped"

    cost_usd = f"{base_cost:.6f}"
    if total.total_tokens:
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
                    usage_by_model=llm.usage_by_model,
                    source={"type": "workflow_run", "id": run.id},
                )
                cost_usd = f"{base_cost + Decimal(record.cost_usd):.6f}"
        except Exception:
            logger.error("workflow_usage_record_failed", exc_info=True, extra={"run_id": run.id})

    step_results = [results[step["id"]] for step in steps]
    succeeded = failed_step is None and not pending
    output = final_output(steps, outputs) if succeeded else None
    if is_goal:
        if failed_step:
            decisions.append(decision("step_failed", step=failed_step["id"], error=failed_step["error"]))
        if succeeded and await remember_outcome(session, settings, run, output or ""):
            decisions.append(decision("memory_saved", project_id=run.project_id))
    changed = await repo.transition(
        run.id,
        RunStatus.completed.value if succeeded else RunStatus.failed.value,
        expected=(RunStatus.running.value,),
        step_results=step_results,
        total_tokens=spent(),
        cost_usd=cost_usd,
        output=output,
        error=(
            None
            if succeeded
            else f"Step '{failed_step['name']}' failed: {failed_step['error']}"
            if failed_step
            else f"Stopped: {stop_reason}" if stop_reason
            else "The workflow could not make progress"
        ),
        **({"decisions": decisions} if is_goal else {}),
    )
    await ApprovalRepository(session).expire_for_workflow_run(run.id)
    if changed:
        await NotificationService(session).notify(
            run.user_id,
            kind="workflow.completed" if succeeded else "workflow.failed",
            title=f"{wf_name} {'completed' if succeeded else 'failed'}",
            body="" if succeeded else (failed_step or {}).get("error") or stop_reason or "",
            resource_type="workflow_run",
            resource_id=run.id,
        )
    await session.commit()


async def _on_failure(session, job, status: str, error: str) -> None:
    repo = WorkflowRepository(session)
    run_id = job.payload.get("run_id")
    run = await repo.get_run(run_id) if isinstance(run_id, int) else None
    if run is None:
        return
    changed = await repo.transition(
        run.id,
        RunStatus.cancelled.value if status == "cancelled" else RunStatus.failed.value,
        expected=OPEN_RUN_STATUSES,
        error=error,
    )
    await ApprovalRepository(session).expire_for_workflow_run(run.id)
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
