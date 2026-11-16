"""Autonomous goal runs: planning, delegation, shared context, critic
review with revisions, budgets/deadline, recovery and project memory."""
import json
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import select, text

from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.domain.jobs.models import BackgroundJob
from app.domain.memory.models import Memory
from app.workers import tasks as tasks_module
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login

PLAN = {
    "rationale": "research then write",
    "steps": [
        {
            "id": "research",
            "name": "Research",
            "agent_id": "research_agent",
            "agent_reason": "needs facts",
            "prompt": "Research: {{input}}",
            "review": {"criteria": "cites facts", "max_revisions": 1},
        },
        {
            "id": "write",
            "name": "Write",
            "agent_id": "writer_agent",
            "agent_reason": "final text",
            "prompt": "Write from {{steps.research.output}}",
            "depends_on": ["research"],
        },
    ],
}


class Fake:
    """Scripted planner/critic LLM plus step agent."""

    def __init__(self, plans=None, verdicts=None, step_tokens=15):
        self.plans = list(plans if plans is not None else [PLAN])
        self.verdicts = list(verdicts or [])
        self.step_tokens = step_tokens
        self.step_prompts: list[str] = []
        self.planner_calls = 0
        self.review_calls = 0

    async def complete(self, client, messages, **kwargs):
        content = messages[-1]["content"]
        if "planning engine" in messages[0]["content"] or "plan was rejected" in content:
            self.planner_calls += 1
            plan = self.plans.pop(0) if len(self.plans) > 1 else self.plans[0]
            return json.dumps(plan), LLMUsage(20, 10, 30)
        self.review_calls += 1
        verdict = self.verdicts.pop(0) if self.verdicts else {"passed": True, "feedback": ""}
        return json.dumps(verdict), LLMUsage(5, 5, 10)

    async def respond(self, agent, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        self.step_prompts.append(prompt)
        return f"result-{len(self.step_prompts)}", LLMUsage(10, 5, self.step_tokens)


@contextmanager
def scripted(fake: Fake):
    async def complete(self, messages, **kwargs):
        return await fake.complete(self, messages, **kwargs)

    async def respond(self, history, registry, model=None, on_tool_call=None):
        return await fake.respond(self, history, registry, model, on_tool_call)

    with (
        patch.object(FallbackLLMClient, "complete", new=complete),
        patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond),
    ):
        yield


async def _start(client, session, headers, **body):
    r = await client.post(
        "/api/v1/workflow-runs/goal", json={"goal": "Summarise the topic", "require_plan_approval": False, **body}, headers=headers
    )
    assert r.status_code == 202, r.text
    job_id = (
        await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))
    ).scalars().first()
    await session.rollback()
    return r.json(), job_id


async def _get(client, headers, run_id):
    return (await client.get(f"/api/v1/workflow-runs/{run_id}", headers=headers)).json()


async def test_goal_run_plans_delegates_reviews_and_remembers(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_owner")
    project_id = await create_project(client, headers, "goalproj")
    run, job_id = await _start(client, session, headers, project_id=project_id)
    assert run["trigger"] if "trigger" in run else True
    assert run["goal"] == "Summarise the topic" and run["workflow_id"] is None
    assert run["budget"]["max_tokens"] > 0 and run["deadline_at"] is not None

    fake = Fake(verdicts=[{"passed": False, "feedback": "cite a source"}, {"passed": True, "feedback": ""}])
    with scripted(fake):
        assert await run_job(job_id) == "completed"

    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert [s["status"] for s in done["step_results"]] == ["completed", "completed"]
    # research ran twice (one revision driven by the critic's feedback)
    assert len(fake.step_prompts) == 3
    assert "cite a source" in fake.step_prompts[1]
    # minimal shared context: the goal and the agent's own role reach it;
    # downstream steps of the plan do not
    assert "<goal>\nSummarise the topic" in fake.step_prompts[0]
    assert "<your_role>Research</your_role>" in fake.step_prompts[0]
    assert "Write" not in fake.step_prompts[0].split("--- Your task ---")[0]
    # the dependent step is told which upstream step it builds on
    assert "<inputs_from>\n- research: Research [completed]" in fake.step_prompts[2]
    assert "result-2" in fake.step_prompts[2]
    kinds = [d["kind"] for d in done["decisions"]]
    assert kinds.count("delegation") == 2 and "plan" in kinds and "memory_saved" in kinds
    outcomes = [d["outcome"] for d in done["decisions"] if d["kind"] == "review"]
    assert outcomes == ["rejected", "passed"]
    assert done["step_results"][0]["revisions"] == 1
    # plan 30 + 3 steps*15 + 2 reviews*10
    assert done["total_tokens"] == 30 + 45 + 20
    saved = (await session.execute(select(Memory))).scalars().all()
    assert len(saved) == 1 and saved[0].project_id == project_id and saved[0].source == "agent"


async def test_invalid_plan_is_repaired_once_then_fails_closed(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_badplan")
    bad = {"steps": [{"id": "a", "agent_id": "nonexistent_agent", "prompt": "x"}]}

    run, job_id = await _start(client, session, headers)
    fake = Fake(plans=[bad, PLAN])
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    assert fake.planner_calls == 2

    run2, job2 = await _start(client, session, headers)
    fake2 = Fake(plans=[bad])
    with scripted(fake2):
        await run_job(job2)
    failed = await _get(client, headers, run2["id"])
    assert failed["status"] == "failed" and failed["error"].startswith("Planning failed")
    assert fake2.step_prompts == [] and fake2.planner_calls == 2


async def test_review_exhaustion_fails_the_step(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_reject")
    run, job_id = await _start(client, session, headers)
    fake = Fake(verdicts=[{"passed": False, "feedback": "wrong"}] * 5)
    with scripted(fake):
        await run_job(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed" and "Rejected by reviewer: wrong" in done["error"]
    assert [s["status"] for s in done["step_results"]] == ["failed", "skipped"]
    # specialist: initial + the one allowed revision; then ONE re-delegation
    # to the general agent with its own bounded revision, then the step fails.
    assert len(fake.step_prompts) == 4
    redelegations = [d for d in done["decisions"] if d["kind"] == "redelegation"]
    assert len(redelegations) == 1 and redelegations[0]["cause"] == "review_rejected"
    assert done["step_results"][0]["agent_id"] == "general_agent"


async def test_token_budget_stops_then_retry_resumes_without_repeating(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_budget")
    run, job_id = await _start(
        client, session, headers, budget={"max_tokens": 1000, "max_revisions": 0}
    )
    fake = Fake(step_tokens=1200)
    with scripted(fake):
        await run_job(job_id)
    stopped = await _get(client, headers, run["id"])
    assert stopped["status"] == "failed" and stopped["error"].startswith("Stopped: Token budget")
    assert [s["status"] for s in stopped["step_results"]] == ["completed", "skipped"]
    assert any(d["kind"] == "budget_stop" for d in stopped["decisions"])
    assert len(fake.step_prompts) == 1

    retried = await client.post(
        f"/api/v1/workflow-runs/{run['id']}/retry",
        json={"budget": {"max_tokens": 50000}},
        headers=headers,
    )
    assert retried.status_code == 202, retried.text
    assert retried.json()["budget"]["max_tokens"] == 50000
    new_job = (
        await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))
    ).scalars().first()
    await session.rollback()
    fake2 = Fake(plans=[PLAN])
    with scripted(fake2):
        assert await run_job(new_job) == "completed"
    # planner not called again; only the unfinished step ran
    assert fake2.planner_calls == 0 and len(fake2.step_prompts) == 1
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed"
    assert any(d["kind"] == "resume" for d in done["decisions"])


async def test_deadline_in_the_past_stops_before_any_work(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_deadline")
    run, job_id = await _start(client, session, headers)
    await session.execute(
        text("UPDATE workflow_runs SET deadline_at = now() - interval '1 minute' WHERE id = :i"),
        {"i": run["id"]},
    )
    await session.commit()
    fake = Fake()
    with scripted(fake):
        await run_job(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed" and done["error"] == "Stopped: Deadline reached"
    assert fake.step_prompts == []


async def test_goal_run_limits_isolation_and_cancel(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_limits")
    other = await register_and_login(client, "goal_limits_other")
    first, _ = await _start(client, session, headers)
    await _start(client, session, headers)
    third = await client.post("/api/v1/workflow-runs/goal", json={"goal": "A third goal"}, headers=headers)
    assert third.status_code == 409
    assert (await client.get(f"/api/v1/workflow-runs/{first['id']}", headers=other)).status_code == 404
    assert (
        await client.post(
            "/api/v1/workflow-runs/goal", json={"goal": "Another user's project", "project_id": 999999}, headers=other
        )
    ).status_code == 404
    assert (
        await client.post("/api/v1/workflow-runs/goal", json={"goal": "short"}, headers=headers)
    ).status_code == 422
    cancelled = await client.post(f"/api/v1/workflow-runs/{first['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"


async def test_list_runs_filters_by_trigger(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "goal_filter")
    run, _ = await _start(client, session, headers)
    goal_only = (await client.get("/api/v1/workflow-runs?trigger=goal", headers=headers)).json()
    manual_only = (await client.get("/api/v1/workflow-runs?trigger=manual", headers=headers)).json()
    assert [r["id"] for r in goal_only] == [run["id"]] and manual_only == []
    assert (await client.get("/api/v1/workflow-runs?trigger=bogus", headers=headers)).status_code == 422
