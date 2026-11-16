"""Executes one workflow run (job type ``workflow_run``).

The run's definition is a DAG of agent steps. Steps whose dependencies
are complete run concurrently (bounded by WORKFLOW_MAX_PARALLEL_STEPS);
each step is one tool-enabled agent call whose prompt is the step's
template with ``{{input}}`` and ``{{steps.<id>.output}}`` filled in.

* Failure is fail-fast: when a step fails, steps that have not started
  are marked ``skipped`` and the run fails with that step's error.
* Progress is durable: ``step_results`` is saved after every step, so
  the API shows a run advancing while it executes.
* Runs are unattended, so there is no approval gate: a tool that needs
  human approval is denied inside a workflow (ToolExecutor).
* All steps share one provider client, so model fallback applies and
  the run's usage is recorded once, costed per model actually used.
"""
import asyncio
import re
import time

from app.agents.base_agent import BaseAgent
from app.agents.model_router import ModelRouter
from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.exceptions import ProviderError
from app.core.logging import get_logger
from app.domain.workflows.models import OPEN_RUN_STATUSES, RunStatus
from app.repositories.workflow_repository import WorkflowRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.services.notification_service import NotificationService
from app.services.usage_service import UsageService
from app.services.workflow_service import WORKFLOW_RUN_JOB
from app.tools.base import ToolContext
from app.tools.registry import ToolRegistry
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


async def _run(session, job) -> None:
    settings = get_settings()
    repo = WorkflowRepository(session)
    run_id = job.payload.get("run_id")
    run = await repo.get_run(run_id) if isinstance(run_id, int) else None
    if run is None:
        return
    if not await repo.transition(
        run.id, RunStatus.running.value, expected=(RunStatus.queued.value,)
    ):
        await session.rollback()
        return
    await session.commit()

    steps: list[dict] = run.definition["steps"]
    from app.domain.workflows.models import Workflow

    workflow = await session.get(Workflow, run.workflow_id)
    project_id = workflow.project_id if workflow is not None else None
    catalog = AgentCatalogService(session, settings)
    agents = {step["id"]: await catalog.resolve(step["agent_id"], run.user_id) for step in steps}
    await session.commit()

    router = ModelRouter(settings)
    default_model = settings.model_for_medium_complexity
    llm = FallbackLLMClient(OpenRouterClient(settings), settings)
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
    total = LLMUsage()

    async def persist() -> None:
        async with db_lock:
            await repo.save_progress(
                run.id, [results[step["id"]] for step in steps], total.total_tokens
            )
            await session.commit()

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
            )
            prompt = render_prompt(step["prompt"], run.input, outputs)
            try:
                reply, usage = await agent.respond_with_tools(
                    [{"role": "user", "content": prompt}], _TOOL_REGISTRY, model=model
                )
            except ProviderError as exc:
                result["status"] = "failed"
                result["error"] = exc.message
            else:
                outputs[step["id"]] = reply[:_STEP_OUTPUT_MAX_CHARS]
                result["status"] = "completed"
                result["output"] = outputs[step["id"]]
                result["tokens"] = usage.total_tokens
                total.input_tokens += usage.input_tokens
                total.output_tokens += usage.output_tokens
                total.total_tokens += usage.total_tokens
            result["latency_ms"] = int((time.monotonic() - started) * 1000)
            await persist()

    pending = {step["id"]: step for step in steps}
    failed_step: dict | None = None
    while pending and failed_step is None:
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

    cost_usd = "0.000000"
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
                cost_usd = record.cost_usd
        except Exception:
            logger.error("workflow_usage_record_failed", exc_info=True, extra={"run_id": run.id})

    step_results = [results[step["id"]] for step in steps]
    succeeded = failed_step is None and not pending
    changed = await repo.transition(
        run.id,
        RunStatus.completed.value if succeeded else RunStatus.failed.value,
        expected=(RunStatus.running.value,),
        step_results=step_results,
        total_tokens=total.total_tokens,
        cost_usd=cost_usd,
        output=final_output(steps, outputs) if succeeded else None,
        error=(
            None
            if succeeded
            else f"Step '{failed_step['name']}' failed: {failed_step['error']}"
            if failed_step
            else "The workflow could not make progress"
        ),
    )
    if changed:
        name = workflow.name if workflow is not None else f"#{run.workflow_id}"
        await NotificationService(session).notify(
            run.user_id,
            kind="workflow.completed" if succeeded else "workflow.failed",
            title=f"Workflow '{name}' {'completed' if succeeded else 'failed'}",
            body="" if succeeded else (failed_step or {}).get("error") or "",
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
    ),
)
