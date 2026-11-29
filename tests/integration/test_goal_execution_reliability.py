"""Planning and goal execution reliability: crash recovery under a new
fencing token, bounded re-runs of interrupted steps, duplicate dispatch,
dependency order and parallel branches, retry without repeating finished
branches, cancellation and ownership, per-step human approval, partial
failure, and compatibility with execution-event retention/archiving.

Worker death is simulated by an exception that is not an ``Exception``
(so ``run_job`` does not handle it), leaving the job and the run exactly
as a killed process would: ``running``, with the step that was executing
recorded as ``running`` in ``step_results``.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.clients.llm.base import LLMUsage
from app.core.config import get_settings
from app.core.exceptions import ProviderError
from app.domain.jobs.models import BackgroundJob
from app.workers.jobs import recover_stale_jobs, run_job
from tests.integration.test_goal_control import ControlFake, _approvals, _latest_job
from tests.integration.test_goal_runs import PLAN, _get, _start, scripted
from tests.platform_helpers import register_and_login


class WorkerKilled(BaseException):
    """Stands in for SIGKILL: escapes every ``except Exception``."""


class ScriptFake(ControlFake):
    """ControlFake with per-step behaviour keyed on a prompt marker:
    ``fail`` -> ProviderError (``times`` per marker, default always),
    ``kill`` -> the worker dies, ``hook`` -> awaited before the step."""

    def __init__(self, *args, fail=None, kill=None, hook=None, delay=0.0, **kw):
        super().__init__(*args, **kw)
        self.fail = dict(fail or {})
        self.kill = kill
        self.hook = hook
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.order: list[str] = []

    async def respond(self, agent, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        task = prompt.split("--- Your task ---\n")[-1]
        if self.hook is not None:
            await self.hook(task)
        if self.kill and self.kill in task:
            self.kill = None
            raise WorkerKilled()
        for marker, left in list(self.fail.items()):
            if marker in task and left != 0:
                self.fail[marker] = left - 1
                self.step_prompts.append(prompt)
                raise ProviderError(f"{marker} provider down")
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        self.order.append(task)
        self.step_prompts.append(prompt)
        return f"out<{task}>", LLMUsage(10, 5, 15)


def _plan(*steps, rationale="test plan"):
    return {"rationale": rationale, "steps": [
        {"name": s["id"].title(), "agent_reason": "r", "agent_id": "research_agent", **s} for s in steps
    ]}


async def _age(session, job_id):
    await session.execute(
        text("UPDATE background_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job_id},
    )
    await session.commit()


async def _job(session, job_id):
    """(status, payload) read fresh, as plain values."""
    from types import SimpleNamespace

    row = (await session.execute(
        select(BackgroundJob.status, BackgroundJob.payload).where(BackgroundJob.id == job_id)
    )).one()
    await session.rollback()
    return SimpleNamespace(status=row.status, payload=row.payload)


def _kinds(run) -> list[str]:
    return [d["kind"] for d in run["decisions"]]


@pytest.fixture
def no_verify(monkeypatch):
    # The requirements verifier is covered elsewhere; here it would only
    # add scripted critic calls to every run.
    monkeypatch.setattr(get_settings(), "goal_verification_enabled", False)


# --- worker crash and recovery ----------------------------------------------


async def test_worker_crash_is_recovered_under_a_new_token_without_repeating_finished_steps(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_crash")
    run, job_id = await _start(client, session, headers)

    with scripted(ScriptFake(kill="Write from")), pytest.raises(WorkerKilled):
        await run_job(job_id)
    mid = await _get(client, headers, run["id"])
    assert mid["status"] == "running" and mid["attempt"] == 0
    assert [s["status"] for s in mid["step_results"]] == ["completed", "running"]

    await _age(session, job_id)
    assert await recover_stale_jobs() == 1
    fake = ScriptFake()
    with scripted(fake):
        assert await run_job(job_id) == "completed"

    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    # planning and the research step were not repeated; only the interrupted step ran
    assert fake.planner_calls == 0 and len(fake.order) == 1 and fake.order[0].startswith("Write from")
    assert done["step_results"][1]["recoveries"] == 1
    # the recovering worker took the run over under a new fencing token,
    # and the job payload moved with it (a later recovery carries it on)
    assert done["attempt"] == 1
    assert (await _job(session, job_id)).payload["attempt"] == 1
    (recovered,) = [d for d in done["decisions"] if d["kind"] == "recovered"]
    assert recovered["interrupted"] == ["write"] and recovered["reused_steps"] == ["research"]
    assert "checkpoint" in _kinds(done)


async def test_a_step_that_keeps_killing_workers_is_failed_not_rerun_forever(
    independent_session_client, independent_session, monkeypatch, no_verify
):
    monkeypatch.setattr(get_settings(), "workflow_step_max_recoveries", 1)
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_poison")
    run, job_id = await _start(client, session, headers)

    for _ in range(2):  # two crashes on the same step
        with scripted(ScriptFake(kill="Write from")), pytest.raises(WorkerKilled):
            await run_job(job_id)
        await _age(session, job_id)
        assert await recover_stale_jobs() == 1

    fake = ScriptFake()
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed"
    assert fake.order == []  # not attempted a third time
    write = done["step_results"][1]
    assert write["status"] == "failed" and write["recoveries"] == 2
    assert "Interrupted 2 time(s)" in write["error"] and "Interrupted 2 time(s)" in done["error"]
    assert done["step_results"][0]["status"] == "completed"


async def test_a_slow_worker_overtaken_by_recovery_neither_writes_nor_cancels_the_run(
    independent_session_client, independent_session, no_verify
):
    """The stale-job reaper gives up on a worker that is in fact alive and
    a second worker recovers the run. The first must be fenced out: it
    must not run further steps, overwrite progress, or -- when its job
    lease turns out to be lost -- cancel the run under the new worker."""
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_slow")
    run, job_id = await _start(client, session, headers)
    second = ScriptFake()

    async def reaped_meanwhile(task):
        if not task.startswith("Research:"):
            return
        await _age(session, job_id)
        assert await recover_stale_jobs() == 1
        with scripted(second):
            assert await run_job(job_id) == "completed"

    first = ScriptFake(hook=reaped_meanwhile)
    with scripted(first):
        result = await run_job(job_id)
    assert result == "skipped"  # its completion was refused: a newer claim owns the job

    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert done["attempt"] == 1
    # the first worker finished its in-flight step but never started 'write'
    assert all(not t.startswith("Write from") for t in first.order)
    assert [t.split(":")[0].split(" ")[0] for t in second.order] == ["Research", "Write"]
    assert done["error"] is None and "job_ended" not in _kinds(done)
    assert (await _job(session, job_id)).status == "completed"


async def test_lease_lost_attempt_does_not_run_on_failure(independent_session, monkeypatch):
    """Generic job runner: an attempt whose heartbeat finds a newer claim
    stops quietly instead of failing/cancelling the domain row."""
    from app.repositories.job_repository import JobRepository
    from app.workers import jobs as jobs_module
    from app.workers.jobs import JobHandler

    monkeypatch.setattr(get_settings(), "job_heartbeat_interval_seconds", 0.05)
    failures: list = []
    session = independent_session

    async def handler_run(_s, job):
        # A reaper re-queue plus a second claim, while this attempt is busy.
        await session.execute(
            text("UPDATE background_jobs SET attempts = attempts + 1 WHERE id = :i"), {"i": job.id}
        )
        await session.commit()
        await asyncio.sleep(5)

    async def on_failure(_s, job, status, error):
        failures.append((status, error))

    monkeypatch.setitem(
        jobs_module.JOB_HANDLERS, "lease_job",
        JobHandler(run=handler_run, on_failure=on_failure, timeout_seconds=lambda: 10, resumable=True),
    )
    job = await JobRepository(session).enqueue("lease_job", {}, None)
    await session.commit()
    assert await run_job(job.id) == "skipped"
    assert failures == []
    assert (await _job(session, job.id)).status == "running"  # the newer attempt's


# --- duplicate dispatch / API restart ----------------------------------------


async def test_duplicate_dispatch_after_an_api_restart_executes_nothing_twice(
    independent_session_client, independent_session, no_verify
):
    """The outbox is at-least-once: after an API restart the relay may
    deliver the same job again while it runs. The run's state lives in
    PostgreSQL, so a fresh API process reads it unchanged, and the second
    delivery is a no-op."""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_dup")
    run, job_id = await _start(client, session, headers)
    seen: dict = {}

    async def redelivered(task):
        if task.startswith("Research:"):
            seen["dup"] = await run_job(job_id)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://restarted") as fresh:
                seen["mid"] = (await fresh.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()

    fake = ScriptFake(hook=redelivered)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    assert seen["dup"] == "skipped"
    assert seen["mid"]["status"] == "running"
    assert [s["status"] for s in seen["mid"]["step_results"]] == ["running", "pending"]
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and fake.planner_calls == 1 and len(fake.order) == 2
    assert await run_job(job_id) == "skipped"  # a late redelivery after completion
    assert len(fake.order) == 2


# --- dependency order, parallel branches, retry -------------------------------


DIAMOND = _plan(
    {"id": "alpha", "prompt": "Alpha {{input}}"},
    {"id": "beta", "prompt": "Beta {{input}}"},
    {"id": "gamma", "prompt": "Gamma {{steps.alpha.output}} {{steps.beta.output}}",
     "depends_on": ["alpha", "beta"]},
)


async def test_dependencies_order_execution_and_independent_branches_run_concurrently(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_dag")
    run, job_id = await _start(client, session, headers)
    fake = ScriptFake(plans=[DIAMOND], delay=0.05)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert fake.max_active == 2  # alpha and beta overlapped
    assert fake.order[-1].startswith("Gamma") and set(t.split()[0] for t in fake.order[:2]) == {"Alpha", "Beta"}
    assert "out<Alpha" in fake.order[-1] and "out<Beta" in fake.order[-1]
    checkpoints = [d for d in done["decisions"] if d["kind"] == "checkpoint"]
    assert [sorted(c["completed"]) for c in checkpoints] == [["alpha", "beta"], ["gamma"]]
    assert checkpoints[-1]["done"] == 3 and checkpoints[-1]["total"] == 3


async def test_a_cyclic_stored_plan_fails_with_a_reason_instead_of_stalling(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_cycle")
    run, job_id = await _start(client, session, headers)
    cyclic = {"steps": [
        {"id": "a", "agent_id": "research_agent", "prompt": "A", "depends_on": ["b"]},
        {"id": "b", "agent_id": "research_agent", "prompt": "B", "depends_on": ["a"]},
    ]}
    import json
    await session.execute(
        text("UPDATE workflow_runs SET definition = CAST(:d AS jsonb) WHERE id = :i"),
        {"d": json.dumps(cyclic), "i": run["id"]},
    )
    await session.commit()
    fake = ScriptFake()
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed" and done["error"] == "Invalid plan: step dependencies contain a cycle"
    assert fake.order == [] and "plan_invalid" in _kinds(done)


async def test_failed_branch_retry_does_not_repeat_the_successful_branch(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_retry")
    run, job_id = await _start(client, session, headers)
    # 'beta' fails for the specialist and for the general-agent fallback
    fake = ScriptFake(plans=[DIAMOND], fail={"Beta": 2})
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    failed = await _get(client, headers, run["id"])
    assert failed["status"] == "failed"
    by_id = {s["id"]: s for s in failed["step_results"]}
    assert by_id["alpha"]["status"] == "completed" and by_id["beta"]["status"] == "failed"
    assert by_id["gamma"]["status"] == "skipped"
    assert by_id["gamma"]["skip_reason"] == "upstream step 'beta' failed"

    r = await client.post(f"/api/v1/workflow-runs/{run['id']}/retry", headers=headers, json={})
    assert r.status_code == 202, r.text
    fake2 = ScriptFake(plans=[DIAMOND])
    with scripted(fake2):
        assert await run_job(await _latest_job(session)) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert [t.split()[0] for t in fake2.order] == ["Beta", "Gamma"]  # alpha kept, not re-run
    assert by_id["alpha"]["output"] == {s["id"]: s for s in done["step_results"]}["alpha"]["output"]


async def test_provider_retries_are_recorded(independent_session_client, independent_session, no_verify):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_retry_log")
    run, job_id = await _start(client, session, headers)
    plan = _plan({"id": "only", "prompt": "Only {{input}}", "retries": 1})
    with scripted(ScriptFake(plans=[plan], fail={"Only": 1})):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    (retry,) = [d for d in done["decisions"] if d["kind"] == "step_retry"]
    assert retry["step"] == "only" and retry["attempt"] == 1


# --- partial failure and deterministic merge ----------------------------------


BRANCHES = _plan(
    {"id": "left", "prompt": "Left {{input}}", "on_error": "continue"},
    {"id": "right", "prompt": "Right {{input}}", "on_error": "continue"},
)


async def test_a_failed_branch_makes_the_result_partial_not_a_clean_success(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_partial")
    run, job_id = await _start(client, session, headers)
    fake = ScriptFake(plans=[BRANCHES], fail={"Left": 2})
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["partial"] is True
    assert fake.merge_calls == 0  # the failed branch is not merged in
    assert done["output"].startswith("out<Right")
    (partial,) = [d for d in done["decisions"] if d["kind"] == "partial_completion"]
    assert partial["failed_steps"] == ["left"]


async def test_all_final_branches_failing_is_a_failure(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_allfail")
    run, job_id = await _start(client, session, headers)
    with scripted(ScriptFake(plans=[BRANCHES], fail={"Left": 2, "Right": 2})):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "failed" and done["partial"] is False
    assert done["error"] == "No final step produced output; failed step(s): left, right"


async def test_merging_branches_is_deterministic_in_plan_order(
    independent_session_client, independent_session, no_verify
):
    """With the merge reviewer unavailable, the fallback output joins the
    branches in definition order, whichever finished first."""
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_merge")
    outputs = []
    for delays in ((0.06, 0.0), (0.0, 0.06)):
        run, job_id = await _start(client, session, headers)

        async def stagger(task, delays=delays):
            await asyncio.sleep(delays[0] if task.startswith("Left") else delays[1])

        with scripted(ScriptFake(plans=[BRANCHES], hook=stagger, merge="not json")):
            assert await run_job(job_id) == "completed"
        done = await _get(client, headers, run["id"])
        assert done["status"] == "completed", done
        outputs.append(done["output"])
    assert outputs[0] == outputs[1]
    assert outputs[0].index("## Left") < outputs[0].index("## Right")


# --- cancellation and ownership ------------------------------------------------


async def test_cancel_mid_run_stops_before_the_next_step_and_closes_the_record(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_cancel")
    other = await register_and_login(client, "rel_cancel_other")
    run, job_id = await _start(client, session, headers)

    async def cancel_during_research(task):
        if task.startswith("Research:"):
            # someone else cannot cancel (or even see) the run
            r = await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=other)
            assert r.status_code == 404
            r = await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)
            assert r.status_code in (200, 202), r.text

    fake = ScriptFake(hook=cancel_during_research)
    with scripted(fake):
        await run_job(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "cancelled" and done["error"] == "Cancelled by user"
    assert all(not t.startswith("Write") for t in fake.order)
    assert [s["status"] for s in done["step_results"]] == ["cancelled", "pending"]
    (cancelled,) = [d for d in done["decisions"] if d["kind"] == "cancelled"]
    assert cancelled["by"] == "user" and cancelled["from_status"] == "running"
    # the stale worker wrote nothing after the cancel
    assert "checkpoint" not in _kinds(done)
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/retry", headers=headers, json={})).status_code == 409


# --- human approval checkpoint --------------------------------------------------


GATED = {**PLAN, "steps": [PLAN["steps"][0], {**PLAN["steps"][1], "requires_approval": True}]}


async def test_step_approval_parks_the_run_and_approval_resumes_from_the_checkpoint(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_gate")
    other = await register_and_login(client, "rel_gate_other")
    run, job_id = await _start(client, session, headers)
    fake = ScriptFake(plans=[GATED])
    with scripted(fake):
        assert await run_job(job_id) == "completed"

    parked = await _get(client, headers, run["id"])
    assert parked["status"] == "paused", parked
    assert [s["status"] for s in parked["step_results"]] == ["completed", "pending"]
    assert parked["step_results"][1]["approval"] == "pending"
    assert parked["config"]["awaiting_approval"] == ["write"]
    (approval,) = await _approvals(client, headers)
    assert approval["tool_id"] == "workflow.step" and approval["arguments"]["step_id"] == "write"
    assert parked["config"]["step_approvals"] == {"write": approval["id"]}
    assert len(fake.order) == 1  # research ran; write waits

    # a plain resume cannot step around the checkpoint; nor can another user decide it
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=headers)).status_code == 409
    assert (await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=other)).status_code == 404

    ok = await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=headers)
    assert ok.status_code == 200, ok.text
    # the decision is single-use
    assert (await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=headers)).status_code == 409
    assert (await client.post(f"/api/v1/approvals/{approval['id']}/reject", headers=headers)).status_code == 409
    queued = await _get(client, headers, run["id"])
    assert queued["status"] == "queued" and queued["attempt"] == 1

    fake2 = ScriptFake(plans=[GATED])
    with scripted(fake2):
        assert await run_job(await _latest_job(session)) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert fake2.planner_calls == 0 and [t.split()[0] for t in fake2.order] == ["Write"]
    assert done["step_results"][1]["approval"] == "approved"
    assert done["config"]["awaiting_approval"] == []
    kinds = _kinds(done)
    assert kinds.index("step_awaiting_approval") < kinds.index("step_decided") < kinds.index("step_approved")
    # exactly one approval request was ever made
    assert len(await _approvals(client, headers, "approved")) == 1


async def test_rejecting_a_step_fails_the_run_and_a_retry_asks_again(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_gate_rej")
    run, job_id = await _start(client, session, headers)
    with scripted(ScriptFake(plans=[GATED])):
        await run_job(job_id)
    (approval,) = await _approvals(client, headers)
    r = await client.post(f"/api/v1/approvals/{approval['id']}/reject", headers=headers, json={"reason": "no"})
    assert r.status_code == 200, r.text

    fake = ScriptFake(plans=[GATED])
    with scripted(fake):
        await run_job(await _latest_job(session))
    failed = await _get(client, headers, run["id"])
    assert failed["status"] == "failed" and fake.order == []
    assert failed["step_results"][1]["approval"] == "rejected"
    assert "Rejected by the owner" in failed["error"]
    assert failed["config"]["step_approvals"] == {}

    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/retry", headers=headers, json={})).status_code == 202
    fake2 = ScriptFake(plans=[GATED])
    with scripted(fake2):
        await run_job(await _latest_job(session))
    again = await _get(client, headers, run["id"])
    assert again["status"] == "paused" and fake2.order == []  # research kept; write asks again
    (fresh,) = await _approvals(client, headers)
    assert fresh["id"] != approval["id"]


async def test_an_expired_step_approval_is_requested_again_on_resume(
    independent_session_client, independent_session, no_verify
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_gate_exp")
    run, job_id = await _start(client, session, headers)
    with scripted(ScriptFake(plans=[GATED])):
        await run_job(job_id)
    (approval,) = await _approvals(client, headers)
    await session.execute(text("UPDATE tool_approvals SET status = 'expired' WHERE id = :i"), {"i": approval["id"]})
    await session.commit()
    assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/resume", headers=headers)).status_code == 202
    fake = ScriptFake(plans=[GATED])
    with scripted(fake):
        await run_job(await _latest_job(session))
    again = await _get(client, headers, run["id"])
    assert again["status"] == "paused" and fake.order == []
    (fresh,) = await _approvals(client, headers)
    assert fresh["id"] != approval["id"]


# --- execution-event retention / archive compatibility ------------------------


async def test_event_retention_and_archiving_leave_goal_run_history_intact(
    independent_session_client, independent_session, no_verify
):
    """Goal-run history (decisions and step checkpoints) lives on the run
    row, not in execution_events; a retention pass far in the future --
    which compacts and archives every terminal chat execution -- must not
    touch it, and the run still reads back whole."""
    import app.services.execution_event_retention as retention
    from app.database.session import get_session_factory

    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "rel_archive")
    run, job_id = await _start(client, session, headers)
    with scripted(ScriptFake()):
        assert await run_job(job_id) == "completed"
    before = await _get(client, headers, run["id"])
    settings = get_settings().model_copy(update={"execution_event_retention_enabled": True})
    await retention.run_retention_pass(
        get_session_factory(), settings, now=datetime.now(timezone.utc) + timedelta(days=365)
    )
    after = await _get(client, headers, run["id"])
    assert after["decisions"] == before["decisions"] and after["step_results"] == before["step_results"]
    assert "checkpoint" in _kinds(after)
