"""Autonomous execution control: plan approval (via the existing approvals
infrastructure), pause/resume, attempt fencing, cost budgets, multi-model
critic with fallback, dynamic delegation and evidence-based merging."""
import json
from decimal import Decimal

from sqlalchemy import select, text

from app.clients.llm.base import LLMUsage
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderError
from app.domain.jobs.models import BackgroundJob, JobStatus
from tests.integration.test_goal_runs import PLAN, Fake, _get, _start, scripted
from tests.platform_helpers import register_and_login

PARALLEL_PLAN = {
    "rationale": "two independent branches",
    "steps": [
        {"id": "left", "name": "Left", "agent_id": "research_agent", "agent_reason": "a",
         "prompt": "Left of {{input}}"},
        {"id": "right", "name": "Right", "agent_id": "coder_agent", "agent_reason": "b",
         "prompt": "Right of {{input}}"},
    ],
}


class ControlFake(Fake):
    """Fake plus hooks: scripted merge, critic errors, step side effects."""

    def __init__(self, *args, merge=None, critic_down_calls=0, on_step=None, step_errors=None, **kw):
        super().__init__(*args, **kw)
        self.merge = merge
        self.critic_down_calls = critic_down_calls  # leading review calls that fail
        self.on_step = on_step
        self.step_errors = list(step_errors or [])
        self.review_models: list[str | None] = []
        self.merge_calls = 0

    async def complete(self, client, messages, **kwargs):
        content = messages[-1]["content"]
        if "merge the results" in content:
            self.merge_calls += 1
            return (self.merge if isinstance(self.merge, str) else json.dumps(self.merge)), LLMUsage(7, 3, 10)
        is_plan = "planning engine" in messages[0]["content"] or "plan was rejected" in content
        text_, usage = await super().complete(client, messages, **kwargs)
        model = kwargs.get("model") or get_settings().openrouter_model
        client._record(model, usage)
        if not is_plan:
            self.review_models.append(kwargs.get("model"))
            if self.critic_down_calls > 0:
                self.critic_down_calls -= 1
                raise ProviderError("critic provider down")
        return text_, usage

    async def respond(self, agent, history, registry, model=None, on_tool_call=None):
        if self.step_errors:
            raise ProviderError(self.step_errors.pop(0))
        if self.on_step is not None:
            await self.on_step(len(self.step_prompts))
        return await super().respond(agent, history, registry, model, on_tool_call)


async def _latest_job(session) -> int:
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()
    return job_id


async def _approvals(client, headers, status="pending"):
    return (await client.get(f"/api/v1/approvals?status={status}", headers=headers)).json()


async def _planned(client, session, headers, **body):
    run, job_id = await _start(client, session, headers, require_plan_approval=True, **body)
    fake = ControlFake()
    with scripted(fake):
        assert await _run(job_id) == "completed"
    return run, fake


async def _run(job_id):
    from app.workers.jobs import run_job

    return await run_job(job_id)


# --- plan approval ---------------------------------------------------------


async def test_plan_is_parked_edited_and_resumed_by_approving_through_approvals(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_plan")
    run, fake = await _planned(client, session, headers)

    parked = await _get(client, headers, run["id"])
    assert parked["status"] == "planned" and fake.step_prompts == [] and fake.planner_calls == 1
    assert parked["total_tokens"] == 30 and len(parked["definition"]["steps"]) == 2
    (approval,) = await _approvals(client, headers)
    assert approval["tool_id"] == "goal.plan" and approval["workflow_run_id"] == run["id"]
    assert [s["id"] for s in approval["arguments"]["steps"]] == ["research", "write"]
    assert parked["config"]["plan_approval_id"] == approval["id"]
    assert any(d["kind"] == "plan_awaiting_approval" for d in parked["decisions"])

    # the user edits the plan: only the research step remains, now unreviewed
    edited = {"steps": [{**PLAN["steps"][0], "review": None}]}
    edited["steps"][0].pop("agent_reason")
    r = await client.put(f"/api/v1/workflow-runs/{run['id']}/plan", json={"definition": edited}, headers=headers)
    assert r.status_code == 200, r.text
    (fresh,) = await _approvals(client, headers)
    assert fresh["id"] != approval["id"] and fresh["arguments"]["steps"][0]["review"] is False
    assert (await _approvals(client, headers, "expired"))[0]["id"] == approval["id"]
    # the superseded approval can no longer start the run
    stale = await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=headers)
    assert stale.status_code == 409

    # an invalid edit is refused
    bad = {"steps": [{"id": "a", "agent_id": "ghost_agent", "prompt": "x"}]}
    assert (
        await client.put(f"/api/v1/workflow-runs/{run['id']}/plan", json={"definition": bad}, headers=headers)
    ).status_code == 422

    # approving through the generic approvals endpoint resumes the run
    ok = await client.post(f"/api/v1/approvals/{fresh['id']}/approve", headers=headers)
    assert ok.status_code == 200, ok.text
    queued = await _get(client, headers, run["id"])
    assert queued["status"] == "queued" and queued["attempt"] == 1
    assert any(d["kind"] == "plan_approved" for d in queued["decisions"])

    fake2 = ControlFake()
    with scripted(fake2):
        assert await _run(await _latest_job(session)) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert fake2.planner_calls == 0 and len(fake2.step_prompts) == 1  # edited plan, no re-plan
    assert [s["id"] for s in done["step_results"]] == ["research"]


async def test_plan_endpoints_approve_reject_expiry_and_isolation(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_plan2")
    other = await register_and_login(client, "ctl_plan2_other")

    run, _ = await _planned(client, session, headers)
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/plan/approve", headers=other)).status_code == 404
    assert (await client.put(f"/api/v1/workflow-runs/{run['id']}/plan", json={"definition": PLAN}, headers=other)).status_code == 404

    # expired approval: cannot approve, but editing re-issues a fresh one
    await session.execute(
        text("UPDATE tool_approvals SET expires_at = now() - interval '1 minute' WHERE workflow_run_id = :r"),
        {"r": run["id"]},
    )
    await session.commit()
    expired = await client.post(f"/api/v1/workflow-runs/{run['id']}/plan/approve", headers=headers)
    assert expired.status_code == 409
    single = {"steps": [{"id": "only", "agent_id": "general_agent", "prompt": "Do {{input}}"}]}
    assert (
        await client.put(f"/api/v1/workflow-runs/{run['id']}/plan", json={"definition": single}, headers=headers)
    ).status_code == 200
    approved = await client.post(f"/api/v1/workflow-runs/{run['id']}/plan/approve", headers=headers)
    assert approved.status_code == 202 and approved.json()["status"] == "queued"
    # nothing left to decide, edit or approve
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/plan/approve", headers=headers)).status_code == 409
    assert (
        await client.put(f"/api/v1/workflow-runs/{run['id']}/plan", json={"definition": single}, headers=headers)
    ).status_code == 409

    rejected_run, _ = await _planned(client, session, headers)
    r = await client.post(
        f"/api/v1/workflow-runs/{rejected_run['id']}/plan/reject", json={"reason": "too broad"}, headers=headers
    )
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["error"] == "Plan rejected: too broad"

    third, _ = await _planned(client, session, headers)
    cancelled = await client.post(f"/api/v1/workflow-runs/{third['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"
    assert await _approvals(client, headers) == []  # cancel closed the pending request


async def test_plan_approval_can_be_disabled_per_run(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_noapproval")
    run, job_id = await _start(client, session, headers, require_plan_approval=False)
    with scripted(ControlFake()):
        await _run(job_id)
    assert (await _get(client, headers, run["id"]))["status"] == "completed"


# --- pause / resume ---------------------------------------------------------


async def test_pause_a_queued_run_then_resume(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_pause_q")
    run, job_id = await _start(client, session, headers)
    paused = await client.post(f"/api/v1/workflow-runs/{run['id']}/pause", headers=headers)
    assert paused.status_code == 202 and paused.json()["status"] == "paused"
    job = await session.get(BackgroundJob, job_id)
    await session.refresh(job)
    assert job.status == JobStatus.cancelled.value
    await session.rollback()
    # the cancelled job does nothing even if delivered
    with scripted(ControlFake()):
        await _run(job_id)
    assert (await _get(client, headers, run["id"]))["status"] == "paused"

    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/pause", headers=headers)).status_code == 409
    resumed = await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=headers)
    assert resumed.status_code == 202 and resumed.json()["status"] == "queued" and resumed.json()["attempt"] == 1
    fake = ControlFake()
    with scripted(fake):
        await _run(await _latest_job(session))
    assert (await _get(client, headers, run["id"]))["status"] == "completed"


async def test_pause_a_running_run_parks_at_a_safe_point_and_resume_skips_finished_steps(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_pause_r")
    run, job_id = await _start(client, session, headers)

    async def request_pause(_n):  # the user hits Pause while step 1 runs
        r = await client.post(f"/api/v1/workflow-runs/{run['id']}/pause", headers=headers)
        assert r.status_code == 202 and r.json()["pause_requested"] is True

    fake = ControlFake(on_step=request_pause)
    with scripted(fake):
        assert await _run(job_id) == "completed"
    paused = await _get(client, headers, run["id"])
    assert paused["status"] == "paused" and paused["pause_requested"] is False
    assert [s["status"] for s in paused["step_results"]] == ["completed", "pending"]
    assert paused["config"]["seconds_left"] >= 30
    assert paused["total_tokens"] == 30 + 15 + 10  # plan + research + its review
    assert len(fake.step_prompts) == 1

    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=headers)).status_code == 202
    fake2 = ControlFake()
    with scripted(fake2):
        await _run(await _latest_job(session))
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert fake2.planner_calls == 0 and len(fake2.step_prompts) == 1  # only the unfinished step ran
    assert done["total_tokens"] == 30 + 15 + 10 + 15  # cumulative, nothing counted twice
    kinds = [d["kind"] for d in done["decisions"]]
    assert "paused" in kinds and "resumed" in kinds


async def test_pause_is_for_goal_runs_and_only_while_active(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_pause_bad")
    run, job_id = await _start(client, session, headers)
    with scripted(ControlFake()):
        await _run(job_id)
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/pause", headers=headers)).status_code == 409
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=headers)).status_code == 409
    assert (await client.post("/api/v1/workflow-runs/999999/pause", headers=headers)).status_code == 404


# --- stale workers ------------------------------------------------------------


async def test_a_job_of_a_superseded_attempt_changes_nothing(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_stale")
    run, job_id = await _start(client, session, headers)
    await session.execute(text("UPDATE workflow_runs SET attempt = 5 WHERE id = :i"), {"i": run["id"]})
    await session.commit()
    fake = ControlFake()
    with scripted(fake):
        await _run(job_id)
    after = await _get(client, headers, run["id"])
    assert after["status"] == "queued" and fake.planner_calls == 0 and fake.step_prompts == []


async def test_a_worker_overtaken_mid_run_stops_and_cannot_write(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_overtaken")
    run, job_id = await _start(client, session, headers)

    async def overtaken(_n):  # a newer attempt takes the run while step 1 runs
        await session.execute(text("UPDATE workflow_runs SET attempt = attempt + 1 WHERE id = :i"), {"i": run["id"]})
        await session.commit()

    fake = ControlFake(on_step=overtaken)
    with scripted(fake):
        await _run(job_id)
    after = await _get(client, headers, run["id"])
    # still 'running' for the new attempt: the old worker neither finished,
    # failed, nor saved anything, and never started the second step
    assert after["status"] == "running" and after["output"] is None
    assert len(fake.step_prompts) == 1
    assert all(s["status"] != "completed" for s in after["step_results"])


# --- cost budget ----------------------------------------------------------------


async def test_cost_budget_stops_the_run_across_planning_and_review(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    monkeypatch.setattr(
        Settings,
        "model_pricing_for",
        lambda self, model: {"input_per_token": Decimal("0.01"), "output_per_token": Decimal("0.01")},
    )
    headers = await register_and_login(client, "ctl_cost")
    run, job_id = await _start(client, session, headers, budget={"max_cost_usd": 0.25})
    assert run["budget"]["max_cost_usd"] == 0.25
    fake = ControlFake()
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed" and done["error"].startswith("Stopped: Cost budget exhausted")
    assert fake.step_prompts == []  # planning alone cost $0.30
    assert done["cost_usd"] == "0.300000"


# --- multi-model critic ---------------------------------------------------------


async def test_per_run_critic_model_is_used_and_recorded(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_critic")
    critic_model = get_settings().model_for_high_complexity
    bad = await client.post(
        "/api/v1/workflow-runs/goal",
        json={"goal": "Summarise the topic", "critic_model": "not/allowed"},
        headers=headers,
    )
    assert bad.status_code == 422
    run, job_id = await _start(client, session, headers, critic_model=critic_model)
    fake = ControlFake()
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["config"]["critic_model"] == critic_model
    review = next(d for d in done["decisions"] if d["kind"] == "review")
    assert review["critic"] == "critic" and review["critic_model"] == critic_model
    # the step review and the final verification both run on the critic model
    assert fake.review_models and set(fake.review_models) == {critic_model}


async def test_critic_outage_falls_back_and_is_recorded(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_critic_down")
    critic_model = get_settings().model_for_high_complexity
    run, job_id = await _start(client, session, headers, critic_model=critic_model)
    fake = ControlFake(critic_down_calls=1)
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done  # the run is not failed over its critic
    review = next(d for d in done["decisions"] if d["kind"] == "review")
    assert review["critic"] == "fallback" and "critic unavailable" in review["note"]
    assert review["outcome"] == "passed"


# --- dynamic collaboration --------------------------------------------------------


async def test_failed_step_is_redelegated_to_the_general_agent_once(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_redelegate")
    run, job_id = await _start(client, session, headers)
    fake = ControlFake(step_errors=["specialist tool crashed"])
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert done["step_results"][0]["agent_id"] == "general_agent"
    move = next(d for d in done["decisions"] if d["kind"] == "redelegation")
    assert (move["step"], move["from_agent"], move["to_agent"]) == ("research", "research_agent", "general_agent")

    # a second failure is final: no endless hand-offs
    run2, job2 = await _start(client, session, headers)
    fake2 = ControlFake(step_errors=["boom", "boom again"])
    with scripted(fake2):
        await _run(job2)
    failed = await _get(client, headers, run2["id"])
    assert failed["status"] == "failed" and "boom again" in failed["error"]


async def test_parallel_branches_are_merged_by_evidence_review(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_merge")
    merged = {
        "output": "Merged answer",
        "conflicts": [{"topic": "date", "resolution": "2024", "basis": "evidence", "branches": ["left", "right"]}],
    }
    run, job_id = await _start(client, session, headers)
    fake = ControlFake(plans=[PARALLEL_PLAN], merge=merged)
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["output"] == "Merged answer"
    assert fake.merge_calls == 1 and len(fake.step_prompts) == 2
    merge = next(d for d in done["decisions"] if d["kind"] == "merge")
    assert merge["outcome"] == "merged" and merge["unresolved"] == 0 and merge["conflicts"][0]["topic"] == "date"
    # parallel branches do not see each other's plan or output
    for prompt in fake.step_prompts:
        assert "<inputs_from>" not in prompt


async def test_failed_merge_keeps_the_branch_outputs(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ctl_merge_bad")
    run, job_id = await _start(client, session, headers)
    fake = ControlFake(plans=[PARALLEL_PLAN], merge="not json")
    with scripted(fake):
        await _run(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and "## Left" in done["output"] and "## Right" in done["output"]
    assert next(d for d in done["decisions"] if d["kind"] == "merge")["outcome"] == "skipped"
