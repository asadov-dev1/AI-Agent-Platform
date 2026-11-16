"""Workflow builder: branching, loops, error handling, pause/resume,
chaining, webhooks, events, templates and duplication."""
from sqlalchemy import select

from app.domain.jobs.models import BackgroundJob
from app.workers.jobs import run_job
from tests.integration.test_workflows import _create, _run, patch_agent
from tests.platform_helpers import register_and_login


async def _latest_job(session) -> int:
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()
    return job_id


async def _get(client, headers, run_id):
    return (await client.get(f"/api/v1/workflow-runs/{run_id}", headers=headers)).json()


async def test_branch_skips_step_and_dependants_continue(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_branch")
    definition = {"steps": [
        {"id": "a", "agent_id": "general_agent", "prompt": "A {{input}}"},
        {"id": "yes", "agent_id": "general_agent", "prompt": "YES {{steps.a.output}}", "depends_on": ["a"],
         "when": {"source": "steps.a.output", "op": "contains", "value": "nomatch"}},
        {"id": "no", "agent_id": "general_agent", "prompt": "NO {{steps.a.output}}", "depends_on": ["a"],
         "when": {"source": "steps.a.output", "op": "not_contains", "value": "nomatch"}},
        {"id": "end", "agent_id": "general_agent", "prompt": "END", "depends_on": ["yes", "no"]},
    ]}
    wf = await _create(client, h, definition)
    run, job_id = await _run(client, session, h, wf["id"])
    with patch_agent([]):
        await run_job(job_id)
    done = await _get(client, h, run["id"])
    st = {s["id"]: s["status"] for s in done["step_results"]}
    assert done["status"] == "completed"
    assert st == {"a": "completed", "yes": "skipped", "no": "completed", "end": "completed"}


async def test_loop_repeats_until_condition_or_max(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_loop")
    wf = await _create(client, h, {"steps": [
        {"id": "a", "agent_id": "general_agent", "prompt": "go",
         "loop": {"until": {"source": "output", "op": "contains", "value": "never-appears"}, "max_iterations": 3}},
    ]})
    run, job_id = await _run(client, session, h, wf["id"])
    prompts: list[str] = []
    with patch_agent(prompts):
        await run_job(job_id)
    done = await _get(client, h, run["id"])
    assert len(prompts) == 3 and done["step_results"][0]["iterations"] == 3
    assert done["step_results"][0]["loop_exhausted"] is True and done["status"] == "completed"


async def test_retry_then_continue_on_error(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_err")
    wf = await _create(client, h, {"steps": [
        {"id": "a", "agent_id": "general_agent", "prompt": "boom", "retries": 1, "on_error": "continue"},
        {"id": "b", "agent_id": "general_agent", "prompt": "after {{steps.a.output}}", "depends_on": ["a"]},
    ]})
    run, job_id = await _run(client, session, h, wf["id"])
    prompts: list[str] = []
    with patch_agent(prompts, fail_on="boom"):
        await run_job(job_id)
    done = await _get(client, h, run["id"])
    assert prompts.count("boom") == 2  # original + 1 retry
    assert done["status"] == "completed"
    assert done["step_results"][0]["status"] == "failed" and done["step_results"][0]["continued"] is True
    assert done["step_results"][1]["status"] == "completed"


async def test_pause_and_resume_plain_workflow(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_pause")
    wf = await _create(client, h)
    run, job_id = await _run(client, session, h, wf["id"])
    r = await client.post(f"/api/v1/workflow-runs/{run['id']}/pause", headers=h)
    assert r.status_code == 202 and r.json()["status"] == "paused"
    r = await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=h)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    with patch_agent([]):
        await run_job(await _latest_job(session))
    assert (await _get(client, h, run["id"]))["status"] == "completed"


async def test_chain_triggers_downstream_with_output(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_chain")
    one = {"steps": [{"id": "a", "agent_id": "general_agent", "prompt": "first"}]}
    two = {"steps": [{"id": "b", "agent_id": "general_agent", "prompt": "second {{input}}"}]}
    up = await _create(client, h, one)
    down = await _create(client, h, two, chain_source_id=up["id"], chain_on="completed")
    run, job_id = await _run(client, session, h, up["id"])
    with patch_agent([]):
        await run_job(job_id)
    runs = (await client.get(f"/api/v1/workflow-runs?workflow_id={down['id']}", headers=h)).json()
    assert len(runs) == 1 and runs[0]["trigger"] == "chain" and runs[0]["input"].startswith("<<first")
    assert runs[0]["config"]["chain_depth"] == 1


async def test_webhook_event_templates_and_duplicate(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    h = await register_and_login(client, "wf_trig")
    other = await register_and_login(client, "wf_other")
    wf = await _create(client, h, trigger_event="order.created")
    # Event trigger
    r = await client.post("/api/v1/workflows/events", json={"name": "order.created", "input": "x"}, headers=h)
    assert r.status_code == 202 and r.json()[0]["trigger"] == "event"
    assert (await client.post("/api/v1/workflows/events", json={"name": "order.created"}, headers=other)).json() == []
    # Webhook: secret shown once, hash stored, unauthenticated call starts a run
    await client.post(f"/api/v1/workflow-runs/{r.json()[0]['id']}/cancel", headers=h)
    assert (await client.post(f"/api/v1/workflows/{wf['id']}/webhook", headers=other)).status_code == 404
    hook = (await client.post(f"/api/v1/workflows/{wf['id']}/webhook", headers=h)).json()
    assert "webhook_secret_hash" not in (await client.get(f"/api/v1/workflows/{wf['id']}", headers=h)).json()
    assert (await client.post("/api/v1/webhooks/workflows/" + "x" * 30, json={})).status_code == 404
    r = await client.post(hook["url_path"], json={"input": "hi"})
    assert r.status_code == 202
    await client.post(f"/api/v1/workflow-runs/{r.json()['run_id']}/cancel", headers=h)
    assert (await client.delete(f"/api/v1/workflows/{wf['id']}/webhook", headers=h)).status_code == 204
    assert (await client.post(hook["url_path"], json={})).status_code == 404
    # Duplicate drops triggers; templates
    dup = (await client.post(f"/api/v1/workflows/{wf['id']}/duplicate", headers=h)).json()
    assert dup["trigger_event"] is None and dup["name"] == "wf (copy)"
    assert (await client.post(f"/api/v1/workflows/{wf['id']}/duplicate", headers=other)).status_code == 404
    tpls = (await client.get("/api/v1/workflows/templates", headers=h)).json()
    assert {t["key"] for t in tpls} >= {"research-and-write", "parallel-analysis", "draft-refine-loop"}
    inst = await client.post("/api/v1/workflows/templates/draft-refine-loop/instantiate", headers=h)
    assert inst.status_code == 201 and len(inst.json()["definition"]["steps"]) == 2
    await client.patch(f"/api/v1/workflows/{dup['id']}", json={"is_template": True}, headers=h)
    run = await client.post(f"/api/v1/workflows/{dup['id']}/runs", json={}, headers=h)
    assert run.status_code == 409
