"""Agent tool execution through the real worker paths.

Each test runs a COMPLETE agent task: the real chat worker
(``_process_chat_message_async``) or workflow job (``run_job``), the real
BaseAgent loop, ToolExecutor, tool registry and tools, against real
PostgreSQL. Only the LLM provider's two methods are scripted, so the
model's choices are deterministic. No external system is contacted.

Covered here (the other agent-tool behaviours have their own suites, see
RELEASE_READINESS_REPORT.md "Agent tool execution"):

* multi-tool task completion, and what the model is shown for each result;
* the executor-wide output bound and malformed tool results/arguments;
* the per-round tool-call cap and unauthorized tool selection;
* cancellation fencing: no tool starts after the execution is cancelled;
* organization agent policy enforced at execution time (chat primary agent,
  orchestration specialists, workflow steps);
* cross-user isolation of a context-bound tool;
* tool metrics.
"""
import json
from unittest.mock import patch

import pytest
from sqlalchemy import select, text

from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.core.metrics import TOOL_CALLS
from app.domain.conversations.models import Conversation, MessageRole, MessageStatus
from app.domain.jobs.models import BackgroundJob
from app.domain.organizations.models import Organization, OrganizationPolicyEntry
from app.domain.workflows.models import Workflow
from app.domain.workspaces.models import Project, Workspace
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.schemas.task_analysis import (
    ComplexityLevel,
    RiskLevel,
    TaskAnalysisResult,
    TaskCategory,
)
from app.tools.calculator_tool import CalculatorTool
from app.tools.executor import MAX_TOOL_OUTPUT_CHARS
from app.workers import tasks as tasks_module
from app.workers.execution_recovery import ExecutionLeaseLost
from app.workers.jobs import run_job
from tests.execution_fixtures import (
    create_conversation,
    create_pending_execution,
    create_user,
)
from tests.platform_helpers import register_and_login

pytestmark = pytest.mark.asyncio


class Script:
    """Scripted provider: ``rounds`` is the list of tool-call batches the
    model requests, one per tool-enabled completion; after them it answers
    ``final``. Every message list it receives is kept for inspection."""

    def __init__(self, rounds: list[list[ToolCall]], final: str = "final answer"):
        self.rounds = list(rounds)
        self.final = final
        self.seen: list[list[dict]] = []
        self.system_prompts: list[str] = []

    def patches(self):
        script = self

        async def complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
            script.seen.append(list(messages))
            script.system_prompts.append(messages[0]["content"])
            if script.rounds:
                return LLMToolResponse(tool_calls=script.rounds.pop(0)), LLMUsage(1, 1, 2)
            return LLMToolResponse(content=script.final), LLMUsage(1, 1, 2)

        async def complete(self, messages, temperature=None, model=None, max_tokens=None, on_text=None):
            # Reviewer / synthesis / forced-final calls.
            return json.dumps({"passed": True, "feedback": ""}) if "review" in str(messages[0]).lower() \
                else script.final, LLMUsage(1, 1, 2)

        client = tasks_module.OpenRouterClient
        return (
            patch.object(client, "complete_with_tools", new=complete_with_tools),
            patch.object(client, "complete", new=complete),
        )

    def tool_messages(self) -> dict[str, str]:
        """tool_call_id -> content of the tool results the model was shown."""
        found = {}
        for messages in self.seen:
            for m in messages:
                if m.get("role") == "tool":
                    found[m["tool_call_id"]] = m["content"]
        return found


async def run_chat(session, script: Script, *, username: str, agent_id: str = "general_agent",
                   project_id: int | None = None) -> int:
    user = await create_user(session, username)
    conversation_id = await create_conversation(session, user)
    if project_id is not None:
        conversation = await session.get(Conversation, conversation_id)
        conversation.project_id = project_id
        await session.commit()
    execution_id = await create_pending_execution(session, user, conversation_id, agent_id=agent_id)
    p1, p2 = script.patches()
    with p1, p2:
        await tasks_module._process_chat_message_async(execution_id)
    return execution_id


async def events(session, execution_id):
    return await ExecutionEventRepository(session).get_all_events(execution_id)


async def org_project(session, owner_id: int, allowed_agents: list[str]) -> int:
    org = Organization(name="Acme", slug=f"acme-{owner_id}", owner_id=owner_id, agent_policy_mode="allowlist")
    session.add(org)
    await session.flush()
    for agent in allowed_agents:
        session.add(OrganizationPolicyEntry(organization_id=org.id, kind="agent", subject=agent))
    workspace = Workspace(owner_id=owner_id, organization_id=org.id, name="team")
    session.add(workspace)
    await session.flush()
    project = Project(workspace_id=workspace.id, owner_id=owner_id, name="p")
    session.add(project)
    await session.commit()
    return project.id


@pytest.fixture(autouse=True)
def plain_single_agent(monkeypatch):
    # The plain single-agent loop: self-review would add reviewer rounds that
    # the scripts here do not model (the review path has its own suites).
    monkeypatch.setattr(tasks_module.get_settings(), "enable_self_review", False)


# ----- tool selection, invocation, results ---------------------------------


async def test_multi_tool_task_completes_and_each_result_reaches_the_model(independent_session):
    script = Script([
        [
            ToolCall(id="a", tool_id="calculator", arguments={"expression": "6 * 7"}),
            ToolCall(id="b", tool_id="current_datetime", arguments={}),
        ],
        [ToolCall(id="c", tool_id="calculator", arguments={"expression": "42 + 1"})],
    ], final="it is 43")

    execution_id = await run_chat(independent_session, script, username="multi_tool")

    shown = script.tool_messages()
    assert shown["a"] == "42" and shown["c"] == "43"
    assert shown["b"] and "failed" not in shown["b"]
    types = [e.event_type for e in await events(independent_session, execution_id)]
    assert types.count("tool_started") == 3 and types.count("tool_completed") == 3
    assert "tool_failed" not in types
    message = await MessageRepository(independent_session).get_fresh(execution_id)
    assert message.status == MessageStatus.completed.value and message.content == "it is 43"


async def test_unauthorized_tool_is_never_run_and_the_task_still_completes(independent_session):
    # general_agent is not granted code_run (a coding-agent tool) nor
    # http_fetch; a model that asks anyway gets a denial, nothing runs.
    script = Script([[
        ToolCall(id="x", tool_id="code_run", arguments={"profile": "python_compile"}),
        ToolCall(id="y", tool_id="no_such_tool", arguments={}),
    ]])

    execution_id = await run_chat(independent_session, script, username="unauth_tool")

    shown = script.tool_messages()
    assert shown["x"].startswith("Permission denied")
    assert shown["y"].startswith("Permission denied")
    evs = await events(independent_session, execution_id)
    assert not [e for e in evs if e.event_type == "tool_started"]
    assert [e.payload["tool_id"] for e in evs if e.event_type == "tool_failed"] == ["code_run", "no_such_tool"]
    assert evs[-1].payload["final_status"] == "completed"


async def test_failed_and_malformed_tool_calls_are_labelled_failures(independent_session, monkeypatch):
    async def returns_none(self, arguments):
        return None  # a tool bug: not a string result

    script = Script([[
        ToolCall(id="bad_args", tool_id="calculator", arguments={"expr": "1"}),
        ToolCall(id="tool_error", tool_id="calculator", arguments={"expression": "1 / 0"}),
        ToolCall(id="ok", tool_id="current_datetime", arguments={}),
    ], [ToolCall(id="none", tool_id="calculator", arguments={"expression": "2"})]])

    real_execute = CalculatorTool.execute

    async def calculator(self, arguments):
        if arguments.get("expression") == "2":
            return await returns_none(self, arguments)
        return await real_execute(self, arguments)

    monkeypatch.setattr(CalculatorTool, "execute", calculator)
    execution_id = await run_chat(independent_session, script, username="malformed_tool")

    shown = script.tool_messages()
    for call_id in ("bad_args", "tool_error", "none"):
        assert shown[call_id].startswith("[tool 'calculator' failed"), shown[call_id]
    assert "Invalid arguments" in shown["bad_args"]
    assert "invalid result" in shown["none"]
    assert not shown["ok"].startswith("[tool")
    evs = await events(independent_session, execution_id)
    outcomes = [e.event_type for e in evs if e.event_type in ("tool_completed", "tool_failed")]
    assert outcomes == ["tool_failed", "tool_failed", "tool_completed", "tool_failed"]
    assert evs[-1].payload["final_status"] == "completed"


async def test_large_tool_output_is_bounded_for_the_model_and_the_event_log(independent_session, monkeypatch):
    huge = "A" * (MAX_TOOL_OUTPUT_CHARS * 5)

    async def flood(self, arguments):
        return huge

    monkeypatch.setattr(CalculatorTool, "execute", flood)
    script = Script([[ToolCall(id="big", tool_id="calculator", arguments={"expression": "1"})]])

    execution_id = await run_chat(independent_session, script, username="big_output")

    shown = script.tool_messages()["big"]
    assert len(shown) < MAX_TOOL_OUTPUT_CHARS + 200
    assert shown.endswith(f"[output truncated: {MAX_TOOL_OUTPUT_CHARS} of {len(huge)} characters shown]")
    completed = [e for e in await events(independent_session, execution_id) if e.event_type == "tool_completed"]
    assert len(json.dumps(completed[0].payload)) < MAX_TOOL_OUTPUT_CHARS * 2


async def test_tool_calls_beyond_the_round_cap_are_not_executed(independent_session):
    calls = [ToolCall(id=f"c{i}", tool_id="calculator", arguments={"expression": f"{i} + 0"}) for i in range(11)]
    script = Script([calls])

    execution_id = await run_chat(independent_session, script, username="round_cap")

    shown = script.tool_messages()
    assert len(shown) == 11  # every call id answered (provider contract)
    assert [shown[f"c{i}"] for i in range(8)] == [str(i) for i in range(8)]
    assert all("Not executed" in shown[f"c{i}"] for i in range(8, 11))
    evs = await events(independent_session, execution_id)
    assert sum(e.event_type == "tool_started" for e in evs) == 8


# ----- cancellation ------------------------------------------------------------


async def test_no_tool_starts_after_the_execution_is_cancelled(independent_session, monkeypatch):
    ran: list[str] = []
    real_execute = CalculatorTool.execute
    execution_ids: list[int] = []

    async def calculator_then_cancel(self, arguments):
        ran.append(arguments["expression"])
        # The user cancels while the first tool runs (what the cancel
        # endpoint commits: status cancelled + an execution_cancelled event).
        await independent_session.execute(
            text("UPDATE executions SET status = 'cancelled' WHERE id = :id"), {"id": execution_ids[0]}
        )
        await independent_session.commit()
        return await real_execute(self, arguments)

    monkeypatch.setattr(CalculatorTool, "execute", calculator_then_cancel)
    original = create_pending_execution

    async def capture(*args, **kwargs):
        execution_id = await original(*args, **kwargs)
        execution_ids.append(execution_id)
        return execution_id

    monkeypatch.setattr(f"{__name__}.create_pending_execution", capture)
    script = Script([[
        ToolCall(id="first", tool_id="calculator", arguments={"expression": "1 + 1"}),
        ToolCall(id="second", tool_id="calculator", arguments={"expression": "2 + 2"}),
    ]])

    with pytest.raises(ExecutionLeaseLost):
        await run_chat(independent_session, script, username="cancel_fence")

    assert ran == ["1 + 1"]  # the second tool never started
    evs = await events(independent_session, execution_ids[0])
    assert sum(e.event_type == "tool_started" for e in evs) == 1
    execution = await ExecutionRepository(independent_session).get_fresh(execution_ids[0])
    assert execution.status == "cancelled"


# ----- organization agent policy at execution time ----------------------------------


async def test_chat_agent_disallowed_by_org_policy_fails_before_any_tool(independent_session):
    owner = await create_user(independent_session, "policy_owner")
    project_id = await org_project(independent_session, owner.id, ["writer_agent"])
    script = Script([[ToolCall(id="a", tool_id="calculator", arguments={"expression": "1"})]])

    execution_id = await run_chat(
        independent_session, script, username="policy_chat", project_id=project_id
    )

    assert script.seen == []  # the model was never called, no tool ran
    evs = await events(independent_session, execution_id)
    assert evs[-1].event_type == "execution_failed"
    assert evs[-1].payload["error_type"] == "AgentNotPermitted"
    execution = await ExecutionRepository(independent_session).get_fresh(execution_id)
    assert execution.status == "failed"


async def test_orchestration_runs_only_policy_permitted_specialists(independent_session, monkeypatch):
    owner = await create_user(independent_session, "orch_policy_owner")
    project_id = await org_project(
        independent_session, owner.id, ["coder_agent", "research_agent", "general_agent"]
    )
    user = await create_user(independent_session, "orch_policy_user")
    conversation_id = await create_conversation(independent_session, user)
    conversation = await independent_session.get(Conversation, conversation_id)
    conversation.project_id = project_id
    await independent_session.commit()
    execution_id = await create_pending_execution(independent_session, user, conversation_id, agent_id="coder_agent")
    message_id = (await independent_session.execute(
        text("SELECT id FROM messages WHERE conversation_id = :c AND role = :r"),
        {"c": conversation_id, "r": MessageRole.user.value},
    )).scalar_one()
    await TaskAnalysisRepository(independent_session).create(
        message_id,
        TaskAnalysisResult(
            task_category=TaskCategory.coding,
            complexity=ComplexityLevel.high,
            required_agents=["coder", "researcher", "writer"],
            estimated_risk_level=RiskLevel.medium,
        ),
    )
    await independent_session.commit()

    ran: list[list[str]] = []
    real_run = tasks_module.MultiAgentOrchestrator.run

    async def spy(self, history, agent_ids, *args, **kwargs):
        ran.append(list(agent_ids))
        return await real_run(self, history, agent_ids, *args, **kwargs)

    script = Script([])
    p1, p2 = script.patches()
    with p1, p2, patch.object(tasks_module.MultiAgentOrchestrator, "run", new=spy):
        await tasks_module._process_chat_message_async(execution_id)

    assert len(ran) == 1
    assert "writer_agent" not in ran[0]
    assert set(ran[0]) <= {"coder_agent", "research_agent", "general_agent"}
    evs = await events(independent_session, execution_id)
    assert evs[-1].payload["final_status"] == "completed"


async def test_workflow_step_agent_disallowed_by_org_policy_fails_the_run(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "wf_policy")
    definition = {"steps": [{"id": "s", "agent_id": "general_agent", "prompt": "do it"}]}
    wf = await client.post("/api/v1/workflows", json={"name": "wf", "definition": definition}, headers=headers)
    assert wf.status_code == 201, wf.text
    owner_id = (await session.get(Workflow, wf.json()["id"])).owner_id
    project_id = await org_project(session, owner_id, ["writer_agent"])
    await session.execute(
        text("UPDATE workflows SET project_id = :p WHERE id = :id"), {"p": project_id, "id": wf.json()["id"]}
    )
    await session.commit()
    run = await client.post(f"/api/v1/workflows/{wf.json()['id']}/runs", json={"input": "x"}, headers=headers)
    assert run.status_code in (200, 201, 202), run.text
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()

    called = []

    async def respond_with_tools(self, *args, **kwargs):
        called.append(1)
        return "ran", LLMUsage(1, 1, 2)

    with patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond_with_tools):
        await run_job(job_id)

    assert called == []
    done = (await client.get(f"/api/v1/workflow-runs/{run.json()['id']}", headers=headers)).json()
    assert done["status"] == "failed"
    assert "not permitted" in (done.get("error") or "")


# ----- isolation and metrics -------------------------------------------------------


async def test_context_bound_tool_only_sees_the_executing_users_data(independent_session):
    from app.services.memory_service import MemoryService

    other = await create_user(independent_session, "isolation_other")
    await MemoryService(independent_session).save(
        other.id, "The other user's launch code is PINEAPPLE-77", kind="fact"
    )
    await independent_session.commit()
    # The memory exists and is findable -- for its owner.
    own = await MemoryService(independent_session).search(other.id, "launch code PINEAPPLE")
    assert own

    script = Script([[ToolCall(id="m", tool_id="memory_search", arguments={"query": "launch code PINEAPPLE"})]])
    await run_chat(independent_session, script, username="isolation_self")

    assert "PINEAPPLE" not in script.tool_messages()["m"]


async def test_tool_metrics_count_outcomes(independent_session):
    def value(outcome):
        return TOOL_CALLS.labels("calculator", outcome)._value.get()

    ok_before, failed_before = value("ok"), value("failed")
    script = Script([[
        ToolCall(id="a", tool_id="calculator", arguments={"expression": "1 + 1"}),
        ToolCall(id="b", tool_id="calculator", arguments={"expression": "1 / 0"}),
    ]])

    await run_chat(independent_session, script, username="tool_metrics")

    assert value("ok") == ok_before + 1
    assert value("failed") == failed_before + 1
