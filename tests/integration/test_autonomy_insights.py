"""Phase 16: agent performance measurement and proactive project insights."""
import json

from sqlalchemy import update

from app.domain.workflows.models import WorkflowRun
from app.workers.jobs import run_job
from tests.integration.test_autonomous_projects import ONE_STEP, _create, spec
from tests.integration.test_goal_control import ControlFake
from tests.integration.test_goal_runs import PLAN, Fake, _get, _start, scripted
from tests.integration.test_goal_verification import VerifyFake, req
from tests.platform_helpers import create_project, register_and_login, user_id_of


async def test_performance_is_measured_from_real_run_history(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "perf_user")
    run, job_id = await _start(client, session, headers, verify_output=False)
    fake = Fake(verdicts=[{"passed": False, "feedback": "cite a source"}, {"passed": True, "feedback": ""}])
    with scripted(fake):
        await run_job(job_id)
    r = await client.get("/api/v1/autonomy/performance?days=7", headers=headers)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["runs"] == 1 and data["run_completion_rate"] == 1.0 and data["total_tokens"] > 0
    research = data["agents"]["research_agent"]
    assert research["steps"] == 1 and research["completion_rate"] == 1.0
    assert research["review_pass_rate"] == 1.0 and research["revision_rate"] == 1.0  # one revision needed
    assert data["agents"]["writer_agent"]["review_pass_rate"] is None  # never reviewed
    assert data["models"]  # per-model buckets carry the routed model
    # isolation: another user measures nothing
    other = await register_and_login(client, "perf_other")
    assert (await client.get("/api/v1/autonomy/performance", headers=other)).json()["runs"] == 0


async def test_failure_causes_and_verification_rates(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "perf_ver")
    run, job_id = await _start(client, session, headers)
    fake = VerifyFake([req(met=False, gap="no sources"), req(met=False, gap="still none")])
    with scripted(fake):
        await run_job(job_id)
    data = (await client.get("/api/v1/autonomy/performance", headers=headers)).json()
    assert data["run_completion_rate"] == 0.0
    assert data["failure_causes"].get("verification") == 1
    assert data["verification_first_pass_rate"] == 0.0


async def test_insights_surface_blockers_and_unmet_requirements_for_authorized_scope(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ins_user")
    project_id = await create_project(client, headers, "insproj")
    run, job_id = await _start(client, session, headers, project_id=project_id)
    fake = VerifyFake([req(met=False, gap="no sources cited"), req(met=False, gap="no sources cited")])
    with scripted(fake):
        await run_job(job_id)
    # an autonomous project awaiting approval, linked to the same project
    body = spec(project_id=project_id, milestones=[
        {"id": "gate", "title": "Gate", "goal": "Do the consequential thing", "requires_approval": True}])
    assert (await client.post("/api/v1/autonomy/projects", json=body, headers=headers)).status_code == 201

    r = await client.get(f"/api/v1/autonomy/insights?project_id={project_id}", headers=headers)
    assert r.status_code == 200, r.text
    items = r.json()
    kinds = {(i["kind"], i["resource_type"]) for i in items}
    assert ("missing_requirement", "workflow_run") in kinds
    assert ("blocker", "autonomous_project") in kinds  # the approval gate
    assert ("blocker", "workflow_run") in kinds  # the failed run
    unmet = next(i for i in items if i["kind"] == "missing_requirement")
    assert "no sources cited" in unmet["detail"] and unmet["action"]["kind"] == "refine_goal"
    assert items == sorted(items, key=lambda i: {"critical": 0, "warning": 1, "info": 2}[i["severity"]])

    # not a member -> 404; unscoped view only covers the caller's own work
    other = await register_and_login(client, "ins_other")
    assert (await client.get(f"/api/v1/autonomy/insights?project_id={project_id}", headers=other)).status_code == 404
    assert (await client.get("/api/v1/autonomy/insights", headers=other)).json() == []
