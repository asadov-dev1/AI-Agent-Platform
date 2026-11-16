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
from app.workers.jobs import recover_stale_jobs, run_job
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


# --- recovery after worker interruption -------------------------------------


async def _age_heartbeat(session, job_id):
    await session.execute(
        text("UPDATE background_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job_id},
    )
    await session.commit()


async def _kill_worker_mid_run(session, job_id, hang_on: str):
    """Runs the job, hangs inside the step whose prompt contains ``hang_on``
    and kills the task from outside (no job/run bookkeeping runs: exactly
    what SIGKILL of the worker leaves behind)."""
    hanging = asyncio.Event()

    async def respond_with_tools(self, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        if hang_on in prompt:
            hanging.set()
            await asyncio.sleep(3600)
        return f"<<{prompt[:12]}>>", LLMUsage(10, 5, 15)

    with patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond_with_tools):
        task = asyncio.create_task(run_job(job_id))
        await asyncio.wait_for(hanging.wait(), timeout=10)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def test_worker_death_requeues_the_run_and_resumes_without_repeating_steps(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_resume")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])

    await _kill_worker_mid_run(session, job_id, hang_on="Write using")
    mid = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert mid["status"] == "running"
    done_before = {s["id"] for s in mid["step_results"] if s["status"] == "completed"}
    assert done_before == {"research", "outline"}

    # Before the lease expires nothing is touched.
    assert await recover_stale_jobs() == 0
    await _age_heartbeat(session, job_id)
    assert await recover_stale_jobs() == 1
    job = (await session.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))).scalar_one()
    await session.refresh(job)
    assert job.status == "queued" and job.attempts == 1
    pending = (await session.execute(
        text("SELECT count(*) FROM outbox WHERE job_id = :j AND status = 'pending'"), {"j": job_id}
    )).scalar_one()
    assert pending == 1
    await session.rollback()

    prompts: list[str] = []
    with patch_agent(prompts):
        assert await run_job(job_id) == "completed"

    # Only the unfinished step ran again, with the earlier outputs.
    assert len(prompts) == 1 and prompts[0].startswith("Write using")
    assert "<<Research: to>>" in prompts[0] and "<<Outline: top>>" in prompts[0]
    final = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert final["status"] == "completed"
    assert [s["status"] for s in final["step_results"]] == ["completed"] * 3
    assert final["total_tokens"] == 45  # 2 reused steps + the resumed one
    job = (await session.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))).scalar_one()
    await session.refresh(job)
    assert job.status == "completed" and job.attempts == 2


async def test_run_fails_once_the_attempt_budget_is_spent(
    independent_session_client, independent_session, monkeypatch
):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "job_max_attempts", 2)
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_budget")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])

    for expected_attempts in (1, 2):
        await _kill_worker_mid_run(session, job_id, hang_on="Write using")
        await _age_heartbeat(session, job_id)
        assert await recover_stale_jobs() == 1
        job = (await session.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))).scalar_one()
        await session.refresh(job)
        assert job.attempts == expected_attempts
        if expected_attempts == 1:
            assert job.status == "queued"
    assert job.status == "failed"
    final = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert final["status"] == "failed" and "stopped responding" in final["error"]
    assert (await client.get("/api/v1/notifications", headers=headers)).json()[0]["kind"] == "workflow.failed"


async def test_cancelled_run_is_not_resurrected_by_recovery(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_cancel_recover")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    await _kill_worker_mid_run(session, job_id, hang_on="Write using")
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)).status_code == 200
    await _age_heartbeat(session, job_id)
    assert await recover_stale_jobs() == 0  # job is cancelled, not running
    prompts: list[str] = []
    with patch_agent(prompts):
        assert await run_job(job_id) == "skipped"
    assert prompts == []


async def test_retry_failed_run_keeps_completed_steps(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_retry")
    other = await register_and_login(client, "wf_retry_other")
    wf = await _create(client, headers)
    run, job_id = await _run(client, session, headers, wf["id"])
    retry_url = f"/api/v1/workflow-runs/{run['id']}/retry"

    # Not retryable while queued/running.
    assert (await client.post(retry_url, headers=headers)).status_code == 409

    with patch_agent([], fail_on="Write using"):
        await run_job(job_id)
    failed = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert failed["status"] == "failed"

    assert (await client.post(retry_url, headers=other)).status_code == 404
    retried = await client.post(retry_url, headers=headers)
    assert retried.status_code == 202, retried.text
    body = retried.json()
    assert body["status"] == "queued" and body["error"] is None and body["completed_at"] is None
    assert {s["id"] for s in body["step_results"]} == {"research", "outline"}
    # A second retry while it is queued is refused.
    assert (await client.post(retry_url, headers=headers)).status_code == 409

    new_job = (
        await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))
    ).scalars().first()
    await session.rollback()
    assert new_job != job_id
    prompts: list[str] = []
    with patch_agent(prompts):
        assert await run_job(new_job) == "completed"
    assert len(prompts) == 1 and prompts[0].startswith("Write using")
    done = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert done["status"] == "completed" and done["total_tokens"] == 45
    assert (await client.post(retry_url, headers=headers)).status_code == 409  # completed

    audit = (await session.execute(text("SELECT count(*) FROM audit_logs WHERE action='workflow.run.retry'"))).scalar_one()
    assert audit == 1
    await session.rollback()


async def test_cancelled_runs_cannot_be_retried(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_retry_cancel")
    wf = await _create(client, headers)
    run, _ = await _run(client, session, headers, wf["id"])
    await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/retry", headers=headers)).status_code == 409
