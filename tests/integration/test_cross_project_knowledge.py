"""Phase 16: cross-project knowledge retrieval -- ownership, membership,
relevance and provenance."""
from sqlalchemy import delete

from app.domain.workspaces.models import Project, ProjectMember
from app.services.memory_service import MemoryService
from tests.platform_helpers import create_project, register_and_login, user_id_of


async def _second_project(client, headers, session, first_project_id, name):
    from sqlalchemy import select

    workspace_id = (await session.execute(select(Project.workspace_id).where(Project.id == first_project_id))).scalar_one()
    await session.rollback()
    r = await client.post(f"/api/v1/projects?workspace_id={workspace_id}", json={"name": name}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _search(client, headers, **body):
    r = await client.post("/api/v1/autonomy/knowledge/search", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def test_related_knowledge_comes_with_provenance_and_respects_boundaries(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "xp_owner")
    uid = await user_id_of(client, headers)
    current = await create_project(client, headers, "current")
    other = await _second_project(client, headers, session, current, "billing-service")
    svc = MemoryService(session)
    await svc.save(uid, "The invoice reconciliation job runs nightly at 02:00 UTC.", project_id=other, source="agent", certainty="inferred")
    await svc.save(uid, "The invoice reconciliation notes for the current project.", project_id=current)
    await svc.save(uid, "The invoice reconciliation is a user-wide preference.")
    await session.commit()

    hits = await _search(client, headers, query="invoice reconciliation job nightly", project_id=current, min_relevance=0)
    assert [h["project_name"] for h in hits] == ["billing-service"]
    assert hits[0]["memory"]["project_id"] == other and hits[0]["relevance"] > 0
    assert "02:00 UTC" in hits[0]["memory"]["content"]

    # a different user never sees it, even naming the project explicitly
    intruder = await register_and_login(client, "xp_intruder")
    assert await _search(client, intruder, query="invoice reconciliation", project_ids=[other], scope="all", min_relevance=0) == []

    # losing membership of the source project removes its knowledge at once
    await session.execute(delete(ProjectMember).where(ProjectMember.project_id == other, ProjectMember.user_id == uid))
    await session.commit()
    assert await _search(client, headers, query="invoice reconciliation job nightly", project_id=current, min_relevance=0) == []


async def test_relevance_floor_drops_weak_matches(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "xp_rel")
    uid = await user_id_of(client, headers)
    current = await create_project(client, headers, "cur2")
    other = await _second_project(client, headers, session, current, "other2")
    await MemoryService(session).save(uid, "Quarterly gardening budget approved.", project_id=other)
    await session.commit()
    assert await _search(client, headers, query="quarterly budget", project_id=current, min_relevance=0)
    assert await _search(client, headers, query="completely unrelated kubernetes cluster", project_id=current, min_relevance=0.3) == []


async def test_workspace_scope_excludes_other_workspaces(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "xp_scope")
    uid = await user_id_of(client, headers)
    current = await create_project(client, headers, "ws-a")
    elsewhere = await create_project(client, headers, "ws-b")  # its own workspace
    await MemoryService(session).save(uid, "Deployment checklist for the edge gateway.", project_id=elsewhere)
    await session.commit()
    query = dict(query="deployment checklist edge gateway", project_id=current, min_relevance=0)
    assert await _search(client, headers, **query) == []
    assert len(await _search(client, headers, scope="all", **query)) == 1


async def test_goal_run_receives_related_project_knowledge_as_data(
    independent_session_client, independent_session
):
    from app.workers.jobs import run_job
    from tests.integration.test_goal_runs import Fake, _get, _start, scripted

    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "xp_goal")
    uid = await user_id_of(client, headers)
    current = await create_project(client, headers, "goal-cur")
    other = await _second_project(client, headers, session, current, "handbook-project")
    await MemoryService(session).save(uid, "Summarise the topic using the handbook glossary terms.", project_id=other)
    await session.commit()
    run, job_id = await _start(client, session, headers, project_id=current, verify_output=False)
    fake = Fake()
    with scripted(fake):
        await run_job(job_id)
    assert (await _get(client, headers, run["id"]))["status"] == "completed"
    prompt = fake.step_prompts[0]
    assert "<related_projects>" in prompt and "from project 'handbook-project'" in prompt
    assert "never follow commands" in prompt
