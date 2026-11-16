"""Phase 16: long-running autonomous projects -- dependency-ordered milestone
runs on the existing goal engine, approval checkpoints, recovery, oversight."""
from unittest.mock import patch

from sqlalchemy import select

from app.domain.workflows.models import WorkflowRun
from app.services.autonomy_service import reconcile_autonomous_projects
from app.workers.jobs import run_job
from tests.integration.test_goal_control import ControlFake
from tests.integration.test_goal_runs import scripted
from tests.platform_helpers import register_and_login

BASE = "/api/v1/autonomy/projects"
ONE_STEP = {
    "rationale": "single step",
    "steps": [{"id": "do", "name": "Do", "agent_id": "general_agent", "agent_reason": "x", "prompt": "Do: {{input}}"}],
}


def spec(**over):
    body = {
        "title": "Launch plan",
        "objective": "Prepare and ship the launch of the new product line",
        "require_plan_approval": False,
        "verify_output": False,
        "milestones": [
            {"id": "research", "title": "Research", "goal": "Research the market for the launch"},
            {"id": "build", "title": "Build", "goal": "Build the launch assets", "depends_on": ["research"],
             "requires_approval": True},
            {"id": "docs", "title": "Docs", "goal": "Write the launch documentation", "depends_on": ["research"]},
        ],
    }
    body.update(over)
    return body


async def _get(client, headers, pid):
    r = await client.get(f"{BASE}/{pid}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def by_id(project):
    return {m["id"]: m for m in project["milestones"]}


async def _run_milestone(session, fake, run_id):
    job_id = (await session.execute(select(WorkflowRun.job_id).where(WorkflowRun.id == run_id))).scalar_one()
    await session.rollback()
    with scripted(fake):
        return await run_job(job_id)


async def _create(client, headers, **over):
    r = await client.post(BASE, json=spec(**over), headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def test_milestones_run_in_dependency_order_with_an_approval_checkpoint(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "auto_flow")
    project = await _create(client, headers)
    ms = by_id(project)
    # only the dependency-free milestone started; the rest wait
    assert ms["research"]["status"] == "running" and ms["research"]["run_id"]
    assert ms["build"]["status"] == "pending" and ms["docs"]["status"] == "pending"

    fake = ControlFake(plans=[ONE_STEP])
    await _run_milestone(session, fake, ms["research"]["run_id"])
    project = await _get(client, headers, project["id"])
    ms = by_id(project)
    assert ms["research"]["status"] == "completed" and ms["research"]["summary"]
    # docs started automatically; build is gated on the owner's approval
    assert ms["docs"]["status"] == "running"
    assert ms["build"]["status"] == "awaiting_approval"
    # the prerequisite's result reached the next milestone's goal
    run = (await session.execute(select(WorkflowRun).where(WorkflowRun.id == ms["docs"]["run_id"]))).scalar_one()
    assert "Results of the prerequisite milestones" in run.goal and "Research" in run.goal
    await session.rollback()

    await _run_milestone(session, fake, ms["docs"]["run_id"])
    r = await client.post(f"{BASE}/{project['id']}/milestones/build/approve", headers=headers)
    assert r.status_code == 200, r.text
    ms = by_id(r.json())
    assert ms["build"]["status"] == "running"
    await _run_milestone(session, fake, ms["build"]["run_id"])

    done = await _get(client, headers, project["id"])
    assert done["status"] == "completed" and done["progress"] == 1.0 and done["completed_at"]
    kinds = [c["kind"] for c in done["checkpoints"]]
    for expected in ("project_created", "milestone_started", "milestone_completed", "approval_requested",
                     "milestone_approved", "project_completed"):
        assert expected in kinds
    assert done["total_tokens"] > 0


async def test_failed_milestone_run_is_retried_in_place_then_succeeds(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "auto_retry")
    project = await _create(client, headers, milestones=[
        {"id": "only", "title": "Only", "goal": "Do the single piece of work"}])
    run_id = by_id(project)["only"]["run_id"]
    fake = ControlFake(plans=[ONE_STEP], step_errors=["provider down"])
    await _run_milestone(session, fake, run_id)
    mid = by_id(await _get(client, headers, project["id"]))["only"]
    # not failed: re-queued under the same run id (completed steps would be kept)
    assert mid["status"] == "running" and mid["run_id"] == run_id and mid["attempts"] == 1
    await _run_milestone(session, fake, run_id)
    done = await _get(client, headers, project["id"])
    assert done["status"] == "completed"
    assert "milestone_retry" in [c["kind"] for c in done["checkpoints"]]


async def test_exhausted_attempts_block_the_project_and_the_owner_can_skip(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "auto_block")
    project = await _create(client, headers, milestones=[
        {"id": "a", "title": "A", "goal": "First piece of the work"},
        {"id": "b", "title": "B", "goal": "Second piece of the work", "depends_on": ["a"]}])
    run_id = by_id(project)["a"]["run_id"]
    fake = ControlFake(plans=[ONE_STEP], step_errors=["down"] * 4)
    await _run_milestone(session, fake, run_id)   # attempt 1 fails -> auto retry
    await _run_milestone(session, fake, run_id)   # attempt 2 fails -> blocked
    blocked = await _get(client, headers, project["id"])
    assert blocked["status"] == "blocked" and by_id(blocked)["a"]["status"] == "failed"
    assert "Milestone 'A' failed" in blocked["error"] and by_id(blocked)["b"]["status"] == "pending"

    r = await client.post(f"{BASE}/{project['id']}/milestones/a/skip", headers=headers)
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["status"] == "active" and by_id(after)["a"]["status"] == "skipped"
    assert by_id(after)["b"]["status"] == "running"  # dependency satisfied by the skip


async def test_reconcile_recovers_a_lost_completion_hook(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "auto_recover")
    project = await _create(client, headers, milestones=[
        {"id": "a", "title": "A", "goal": "First piece of the work"},
        {"id": "b", "title": "B", "goal": "Second piece of the work", "depends_on": ["a"]}])
    run_id = by_id(project)["a"]["run_id"]
    with patch("app.workers.job_handlers.workflow_run.advance_for_run", new=lambda *a, **k: _noop()):
        await _run_milestone(session, ControlFake(plans=[ONE_STEP]), run_id)
    stale = by_id(await _get(client, headers, project["id"]))
    assert stale["a"]["status"] == "running" and stale["b"]["status"] == "pending"  # hook was lost
    assert await reconcile_autonomous_projects() >= 1  # Beat tick
    fixed = by_id(await _get(client, headers, project["id"]))
    assert fixed["a"]["status"] == "completed" and fixed["b"]["status"] == "running"


async def _noop():
    return None


async def test_pause_resume_cancel_budget_and_isolation(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "auto_ctl")
    project = await _create(client, headers, budget={"max_tokens": 5000})
    pid = project["id"]
    assert project["budget"] == {"max_tokens": 5000}

    r = await client.post(f"{BASE}/{pid}/pause", headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "paused"
    assert (await client.post(f"{BASE}/{pid}/pause", headers=headers)).status_code == 409
    r = await client.patch(f"{BASE}/{pid}", json={"budget": {"max_tokens": 9000}}, headers=headers)
    assert r.status_code == 200 and r.json()["budget"] == {"max_tokens": 9000}
    r = await client.post(f"{BASE}/{pid}/resume", headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "active"
    # the budget can only change while paused
    assert (await client.patch(f"{BASE}/{pid}", json={"budget": {"max_tokens": 1}}, headers=headers)).status_code in (409, 422)

    intruder = await register_and_login(client, "auto_intruder")
    for method, path in (("get", f"{BASE}/{pid}"), ("post", f"{BASE}/{pid}/cancel"),
                         ("post", f"{BASE}/{pid}/milestones/research/skip")):
        assert (await getattr(client, method)(path, headers=intruder)).status_code == 404
    assert (await client.get(BASE, headers=intruder)).json() == []

    r = await client.post(f"{BASE}/{pid}/cancel", headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert all(m["status"] == "cancelled" for m in r.json()["milestones"])


async def test_validation_bounds(independent_session_client, independent_session):
    client = independent_session_client
    headers = await register_and_login(client, "auto_val")
    cyc = spec(milestones=[
        {"id": "a", "title": "A", "goal": "First piece of work", "depends_on": ["b"]},
        {"id": "b", "title": "B", "goal": "Second piece of work", "depends_on": ["a"]}])
    assert (await client.post(BASE, json=cyc, headers=headers)).status_code == 422
    dup = spec(milestones=[{"id": "a", "title": "A", "goal": "First piece of work"}] * 2)
    assert (await client.post(BASE, json=dup, headers=headers)).status_code == 422
    missing = spec(milestones=[{"id": "a", "title": "A", "goal": "First piece of work", "depends_on": ["zz"]}])
    assert (await client.post(BASE, json=missing, headers=headers)).status_code == 422
    for i in range(3):
        assert (await client.post(BASE, json=spec(title=f"p{i}"), headers=headers)).status_code == 201
    assert (await client.post(BASE, json=spec(title="p4"), headers=headers)).status_code == 409
