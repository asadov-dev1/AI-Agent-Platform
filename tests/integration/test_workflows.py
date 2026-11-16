"""Workflow API, run execution (DAG, parallel, failure) and scheduler."""
import asyncio
from unittest.mock import patch

from sqlalchemy import select, text

from app.clients.llm.base import LLMUsage
from app.clients.llm.exceptions import ProviderError
from app.domain.jobs.models import BackgroundJob
from app.domain.usages.models import UsageRecord
from app.domain.workflows.models import WorkflowRun
from app.services.workflow_service import dispatch_due_workflows
from app.workers import tasks as tasks_module
from app.workers.jobs import run_job
from tests.platform_helpers import register_and_login

DEFINITION = {
    "steps": [
        {"id": "research", "agent_id": "research_agent", "prompt": "Research: {{input}}"},
        {"id": "outline", "agent_id": "writer_agent", "prompt": "Outline: {{input}}"},
        {
            "id": "draft",
            "agent_id": "writer_agent",
            "prompt": "Write using {{steps.research.output}} and {{steps.outline.output}}",
            "depends_on": ["research", "outline"],
        },
    ]
}


def patch_agent(prompts: list, fail_on: str | None = None, delay: float = 0):
    async def respond_with_tools(self, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        prompts.append(prompt)
        if delay:
            await asyncio.sleep(delay)
        if fail_on and fail_on in prompt:
            raise ProviderError("provider exploded")
        return f"<<{prompt[:12]}>>", LLMUsage(10, 5, 15)

    return patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond_with_tools)


async def _create(client, headers, definition=DEFINITION, **extra):
    r = await client.post(
        "/api/v1/workflows", json={"name": "wf", "definition": definition, **extra}, headers=headers
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _run(client, session, headers, wf_id, text_in="topic"):
    r = await client.post(f"/api/v1/workflows/{wf_id}/runs", json={"input": text_in}, headers=headers)
    assert r.status_code == 202, r.text
    job_id = (
        await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))
    ).scalars().first()
    await session.rollback()
    return r.json(), job_id


async def test_dag_run_passes_outputs_between_steps_and_records_usage(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_owner")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    assert run["status"] == "queued"
    assert (
        await client.post(f"/api/v1/workflows/{wf['id']}/runs", json={}, headers=headers)
    ).status_code == 409

    prompts: list[str] = []
    with patch_agent(prompts):
        assert await run_job(job_id) == "completed"

    done = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert done["status"] == "completed" and done["total_tokens"] == 45
    assert [s["status"] for s in done["step_results"]] == ["completed"] * 3
    draft_prompt = next(p for p in prompts if p.startswith("Write using"))
    assert "<<Research: to>>" in draft_prompt and "<<Outline: top>>" in draft_prompt
    assert done["output"].startswith("<<Write using")
    usage = (await session.execute(select(UsageRecord))).scalar_one()
    assert usage.total_tokens == 45
    assert usage.record_metadata["source"] == {"type": "workflow_run", "id": run["id"]}
    notes = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert notes[0]["kind"] == "workflow.completed"


async def test_a_failing_step_fails_the_run_and_skips_dependents(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_fail")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    with patch_agent([], fail_on="Outline:"):
        await run_job(job_id)
    done = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert done["status"] == "failed" and "provider exploded" in done["error"]
    statuses = {s["id"]: s["status"] for s in done["step_results"]}
    assert statuses["outline"] == "failed" and statuses["draft"] == "skipped"
    assert done["output"] is None
    assert (await client.get("/api/v1/notifications", headers=headers)).json()[0]["kind"] == "workflow.failed"


async def test_independent_steps_run_in_parallel(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_parallel")
    wf = await _create(
        client,
        headers,
        {"steps": [{"id": f"s{i}", "agent_id": "general_agent", "prompt": "p"} for i in range(3)]},
    )
    _, job_id = await _run(client, session, headers, wf["id"])
    loop = asyncio.get_running_loop()
    started = loop.time()
    with patch_agent([], delay=0.4):
        await run_job(job_id)
    assert loop.time() - started < 1.0  # sequential would take >= 1.2s


async def test_cancel_run(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_cancel")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    cancelled = await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"
    assert (
        await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)
    ).status_code == 409
    prompts: list[str] = []
    with patch_agent(prompts):
        assert await run_job(job_id) == "skipped"
    assert prompts == []


async def test_workflow_validation_and_ownership(independent_session_client):
    client = independent_session_client
    owner = await register_and_login(client, "wf_val_owner")
    other = await register_and_login(client, "wf_val_other")
    bad = {"steps": [{"id": "a", "agent_id": "no_such_agent", "prompt": "x"}]}
    assert (
        await client.post("/api/v1/workflows", json={"name": "w", "definition": bad}, headers=owner)
    ).status_code == 422
    model_bad = {"steps": [{"id": "a", "agent_id": "general_agent", "prompt": "x", "model": "evil/model"}]}
    assert (
        await client.post("/api/v1/workflows", json={"name": "w", "definition": model_bad}, headers=owner)
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/workflows",
            json={"name": "w", "definition": DEFINITION, "schedule_interval_minutes": 1},
            headers=owner,
        )
    ).status_code == 422

    wf = await _create(client, owner)
    for call in (
        client.get(f"/api/v1/workflows/{wf['id']}", headers=other),
        client.patch(f"/api/v1/workflows/{wf['id']}", json={"name": "z"}, headers=other),
        client.delete(f"/api/v1/workflows/{wf['id']}", headers=other),
        client.post(f"/api/v1/workflows/{wf['id']}/runs", json={}, headers=other),
    ):
        assert (await call).status_code == 404
    assert (await client.get("/api/v1/workflows", headers=other)).json() == []
    foreign = {"steps": [{"id": "a", "agent_id": "custom:1", "prompt": "x"}]}
    assert (
        await client.post("/api/v1/workflows", json={"name": "w", "definition": foreign}, headers=other)
    ).status_code == 422


async def test_scheduler_starts_due_runs_once_and_skips_busy_workflows(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_sched")
    due = await _create(client, headers, schedule_interval_minutes=5, schedule_input="nightly")
    busy = await _create(client, headers, schedule_interval_minutes=5)
    paused = await _create(client, headers, schedule_interval_minutes=5, is_enabled=False)
    assert due["next_run_at"] is not None and paused["next_run_at"] is None

    assert await dispatch_due_workflows() == 0
    await session.execute(
        text("UPDATE workflows SET next_run_at = now() - interval '1 minute' WHERE next_run_at IS NOT NULL")
    )
    await session.commit()
    await client.post(f"/api/v1/workflows/{busy['id']}/runs", json={}, headers=headers)

    assert await dispatch_due_workflows() == 1
    assert await dispatch_due_workflows() == 0
    runs = (
        await session.execute(select(WorkflowRun).where(WorkflowRun.workflow_id == due["id"]))
    ).scalars().all()
    assert len(runs) == 1 and runs[0].trigger == "schedule" and runs[0].input == "nightly"
    after = (await client.get(f"/api/v1/workflows/{busy['id']}", headers=headers)).json()
    assert after["next_run_at"] is not None


async def test_run_snapshot_is_unaffected_by_later_edits(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_snapshot")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    one = {"steps": [{"id": "only", "agent_id": "general_agent", "prompt": "changed"}]}
    assert (
        await client.patch(f"/api/v1/workflows/{wf['id']}", json={"definition": one}, headers=headers)
    ).status_code == 200
    prompts: list[str] = []
    with patch_agent(prompts):
        await run_job(job_id)
    assert len(prompts) == 3 and "changed" not in prompts
    # The in-flight run still blocks deletion until it finishes.
    assert (await client.delete(f"/api/v1/workflows/{wf['id']}", headers=headers)).status_code == 204
