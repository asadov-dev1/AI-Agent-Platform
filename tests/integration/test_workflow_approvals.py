"""Approval handling for unattended workflow runs (WorkflowApprovalGate)."""
import asyncio
from unittest.mock import patch

import pytest
from sqlalchemy import select, text

from app.clients.llm.base import LLMUsage
from app.core.config import get_settings
from app.domain.approvals.models import ToolApproval
from app.domain.jobs.models import BackgroundJob
from app.tools.base import Tool, ToolRiskLevel
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry
from app.workers import tasks as tasks_module
from app.workers.jobs import run_job
from tests.platform_helpers import register_and_login

DEFINITION = {"steps": [{"id": "act", "agent_id": "general_agent", "prompt": "do it"}]}


class DangerousTool(Tool):
    id = "dangerous"
    description = "needs approval"
    input_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    risk_level = ToolRiskLevel.high
    requires_approval = True
    ran = 0

    async def execute(self, arguments):
        DangerousTool.ran += 1
        return "did the dangerous thing"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "approval_poll_interval_seconds", 0.05)
    monkeypatch.setattr(settings, "approval_timeout_seconds", 5.0)
    DangerousTool.ran = 0


class _Registry(ToolRegistry):
    def get(self, tool_id):
        return DangerousTool() if tool_id == "dangerous" else None


def patch_agent(calls: int = 1, outcomes: list | None = None):
    async def respond_with_tools(self, history, registry, model=None, on_tool_call=None):
        executor = ToolExecutor(
            _Registry(), context=self._tool_context, approval_gate=self._approval_gate
        )
        for _ in range(calls):
            result = await executor.execute("dangerous", {})
            if outcomes is not None:
                outcomes.append(result)
        return "finished", LLMUsage(1, 1, 2)

    return patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond_with_tools)


async def _start(client, session, username):
    headers = await register_and_login(client, username)
    wf = await client.post("/api/v1/workflows", json={"name": "wf", "definition": DEFINITION}, headers=headers)
    assert wf.status_code == 201, wf.text
    run = await client.post(f"/api/v1/workflows/{wf.json()['id']}/runs", json={"input": "x"}, headers=headers)
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()
    return headers, run.json(), job_id


async def _wait_for_approval(client, headers):
    for _ in range(200):
        pending = (await client.get("/api/v1/approvals?status=pending", headers=headers)).json()
        if pending:
            return pending[0]
        await asyncio.sleep(0.02)
    raise AssertionError("no approval request appeared")


@pytest.mark.parametrize("decision, ran", [("approve", 1), ("reject", 0)])
async def test_owner_decision_gates_the_tool_in_an_unattended_run(
    independent_session_client, independent_session, decision, ran
):
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, f"wfa_{decision}")
    outcomes: list = []
    with patch_agent(outcomes=outcomes):
        worker = asyncio.create_task(run_job(job_id))
        approval = await _wait_for_approval(client, headers)
        assert approval["workflow_run_id"] == run["id"] and approval["execution_id"] is None
        assert not worker.done()  # blocked on the human
        notes = (await client.get("/api/v1/notifications", headers=headers)).json()
        assert notes[0]["kind"] == "approval.requested" and "Workflow 'wf'" in notes[0]["body"]
        r = await client.post(f"/api/v1/approvals/{approval['id']}/{decision}", headers=headers)
        assert r.status_code == 200
        assert await asyncio.wait_for(worker, timeout=10) == "completed"
    assert DangerousTool.ran == ran
    assert outcomes[0].success is (decision == "approve")
    done = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert done["status"] == "completed"


async def test_unanswered_request_is_denied_and_the_run_continues(
    independent_session_client, independent_session, monkeypatch
):
    monkeypatch.setattr(get_settings(), "approval_timeout_seconds", 0.3)
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, "wfa_silent")
    outcomes: list = []
    with patch_agent(outcomes=outcomes):
        assert await asyncio.wait_for(run_job(job_id), timeout=10) == "completed"
    assert DangerousTool.ran == 0 and "no answer in time" in outcomes[0].output
    row = (await session.execute(select(ToolApproval))).scalar_one()
    approval_id, status = row.id, row.status
    await session.rollback()
    assert status == "expired"
    # Too late to approve.
    assert (await client.post(f"/api/v1/approvals/{approval_id}/approve", headers=headers)).status_code == 409


async def test_deny_mode_never_asks(independent_session_client, independent_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "workflow_approval_mode", "deny")
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, "wfa_deny")
    outcomes: list = []
    with patch_agent(outcomes=outcomes):
        assert await run_job(job_id) == "completed"
    assert DangerousTool.ran == 0 and "disabled" in outcomes[0].output
    assert (await session.execute(select(ToolApproval))).first() is None
    await session.rollback()


async def test_per_run_cap_denies_further_requests(
    independent_session_client, independent_session, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "workflow_max_approvals_per_run", 1)
    monkeypatch.setattr(settings, "approval_timeout_seconds", 0.2)
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, "wfa_cap")
    outcomes: list = []
    with patch_agent(calls=3, outcomes=outcomes):
        assert await asyncio.wait_for(run_job(job_id), timeout=15) == "completed"
    assert [("no answer" in o.output, "too many" in o.output) for o in outcomes] == [
        (True, False), (False, True), (False, True),
    ]
    assert len((await session.execute(select(ToolApproval))).scalars().all()) == 1
    await session.rollback()


async def test_cancelling_the_run_closes_pending_requests(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, "wfa_cancel")
    with patch_agent():
        worker = asyncio.create_task(run_job(job_id))
        approval = await _wait_for_approval(client, headers)
        assert (await client.post(f"/api/v1/workflow-runs/{run['id']}/cancel", headers=headers)).status_code == 200
        # The denial (request closed) lets the step wind down; either way the
        # cancelled job/run is never revived and the tool never runs.
        assert await asyncio.wait_for(worker, timeout=30) in ("cancelled", "skipped")
    run_now = (await client.get(f"/api/v1/workflow-runs/{run['id']}", headers=headers)).json()
    assert run_now["status"] == "cancelled"
    assert (await client.get("/api/v1/approvals?status=pending", headers=headers)).json() == []
    assert (await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=headers)).status_code == 409
    assert DangerousTool.ran == 0


async def test_other_users_cannot_decide_a_workflow_approval(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, run, job_id = await _start(client, session, "wfa_owner")
    stranger = await register_and_login(client, "wfa_stranger")
    with patch_agent():
        worker = asyncio.create_task(run_job(job_id))
        approval = await _wait_for_approval(client, headers)
        assert (await client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=stranger)).status_code == 404
        assert (await client.get("/api/v1/approvals", headers=stranger)).json() == []
        await client.post(f"/api/v1/approvals/{approval['id']}/reject", headers=headers)
        await asyncio.wait_for(worker, timeout=10)
    assert DangerousTool.ran == 0


def test_config_rejects_an_approval_window_longer_than_the_run_deadline():
    from app.core.config import ensure_valid_runtime_config

    base = get_settings().model_copy(
        update={"approval_timeout_seconds": 100.0, "workflow_run_timeout_seconds": 50.0}
    )
    with pytest.raises(RuntimeError, match="WORKFLOW_RUN_TIMEOUT_SECONDS"):
        ensure_valid_runtime_config(base)
    ensure_valid_runtime_config(base.model_copy(update={"workflow_approval_mode": "deny"}))
