import json

import pytest

from app.agents.base_agent import BaseAgent
from app.agents.reviewer import Reviewer
from app.agents.self_reviewing_executor import SelfReviewingExecutor
from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.clients.llm.exceptions import ProviderError
from app.schemas.review import ReviewResult, ToolEvidence
from app.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class FakeReviewClient:
    """For testing Reviewer directly -- returns a canned JSON review."""

    def __init__(self, response: dict | str | None = None, raise_error: bool = False):
        self._response = response if isinstance(response, str) else json.dumps(response or {})
        self._raise_error = raise_error

    async def complete(self, messages, temperature=None, model=None):
        if self._raise_error:
            raise ProviderError("simulated provider failure")
        return self._response, LLMUsage()


async def test_reviewer_returns_passing_result():
    client = FakeReviewClient({"passed": True, "feedback": ""})
    result = await Reviewer(client).review("task", "draft")
    assert result == ReviewResult(passed=True, feedback="")


async def test_reviewer_returns_failing_result_with_feedback():
    client = FakeReviewClient({"passed": False, "feedback": "missing an example"})
    result = await Reviewer(client).review("task", "draft")
    assert result.passed is False
    assert result.feedback == "missing an example"


async def test_reviewer_returns_none_on_provider_failure():
    client = FakeReviewClient(raise_error=True)
    result = await Reviewer(client).review("task", "draft")
    assert result is None


async def test_reviewer_returns_none_on_malformed_response():
    client = FakeReviewClient("not valid json")
    result = await Reviewer(client).review("task", "draft")
    assert result is None


class ScriptedAgentClient:
    """Drives BaseAgent.respond_with_tools deterministically: each
    call to complete_with_tools returns the next scripted draft."""

    def __init__(self, drafts: list[str]):
        self._drafts = list(drafts)
        self.calls = 0

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.calls += 1
        return LLMToolResponse(content=self._drafts.pop(0)), LLMUsage()


class ScriptedReviewClient:
    """Drives Reviewer.review deterministically via a list of verdicts."""

    def __init__(self, verdicts: list[dict]):
        self._verdicts = list(verdicts)
        self.calls = 0

    async def complete(self, messages, temperature=None, model=None):
        self.calls += 1
        return json.dumps(self._verdicts.pop(0)), LLMUsage()


async def test_executor_returns_draft_immediately_when_review_passes():
    agent = BaseAgent(ScriptedAgentClient(["first draft"]), system_prompt="x")
    reviewer = Reviewer(ScriptedReviewClient([{"passed": True, "feedback": ""}]))
    executor = SelfReviewingExecutor(agent, reviewer, ToolRegistry(), max_corrections=1)

    result, _usage = await executor.run([{"role": "user", "content": "do the thing"}])

    assert result == "first draft"


async def test_executor_corrects_once_when_review_fails_then_passes():
    agent_client = ScriptedAgentClient(["bad draft", "corrected draft"])
    agent = BaseAgent(agent_client, system_prompt="x")
    reviewer = Reviewer(
        ScriptedReviewClient([
            {"passed": False, "feedback": "too vague"},
            {"passed": True, "feedback": ""},
        ])
    )
    executor = SelfReviewingExecutor(agent, reviewer, ToolRegistry(), max_corrections=1)

    result, _usage = await executor.run([{"role": "user", "content": "do the thing"}])

    assert result == "corrected draft"
    assert agent_client.calls == 2  # original + one correction


async def test_executor_returns_best_effort_draft_when_correction_budget_exhausted():
    """Never loops forever -- with max_corrections=1, at most 2 total
    generations happen even if review keeps failing."""
    agent_client = ScriptedAgentClient(["draft 1", "draft 2"])
    agent = BaseAgent(agent_client, system_prompt="x")
    reviewer = Reviewer(
        ScriptedReviewClient([
            {"passed": False, "feedback": "still wrong"},
            {"passed": False, "feedback": "still wrong again"},
        ])
    )
    executor = SelfReviewingExecutor(agent, reviewer, ToolRegistry(), max_corrections=1)

    result, _usage = await executor.run([{"role": "user", "content": "do the thing"}])

    assert result == "draft 2"  # best-effort last draft, not an error
    assert agent_client.calls == 2


async def test_executor_uses_unreviewed_draft_when_reviewer_unavailable():
    agent = BaseAgent(ScriptedAgentClient(["only draft"]), system_prompt="x")
    reviewer = Reviewer(FakeReviewClient(raise_error=True))
    executor = SelfReviewingExecutor(agent, reviewer, ToolRegistry(), max_corrections=1)

    result, _usage = await executor.run([{"role": "user", "content": "do the thing"}])

    assert result == "only draft"


# --- Regression: live execution 405 ---------------------------------
# The calculator returned the correct result (545267), the reviewer
# rejected the answer anyway, the agent repeated the identical
# calculator call, and the run ended in
# self_review_correction_budget_exhausted. The reviewer had been shown
# only the request and the draft text -- never the tool result -- so it
# could only "check" the figure by recomputing it itself.

_EXEC_405_EXPRESSION = "739 * 738 - 115"  # == 545267
_EXEC_405_TASK = f"What is {_EXEC_405_EXPRESSION}? Use the calculator."


class CalculatorAgentClient:
    """A model that answers every turn the way the live one did: call
    the calculator, then report whatever the tool returned."""

    def __init__(self):
        self.tool_requests = 0

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        last = messages[-1]
        if last["role"] == "tool":
            return LLMToolResponse(content=f"The result is {last['content']}."), LLMUsage()
        self.tool_requests += 1
        call = ToolCall(
            id=f"call_{self.tool_requests}",
            tool_id="calculator",
            arguments={"expression": _EXEC_405_EXPRESSION},
        )
        return LLMToolResponse(tool_calls=[call]), LLMUsage()


class RecomputingReviewClient:
    """A reviewer model that, like the live one, cannot do the
    arithmetic itself: it rejects the figure unless it has been shown
    a tool execution record that backs it."""

    def __init__(self):
        self.prompts: list[str] = []

    async def complete(self, messages, temperature=None, model=None):
        prompt = messages[0]["content"]
        self.prompts.append(prompt)
        if "Tool execution record" in prompt and "545267" in prompt.split(
            "Tool execution record", 1
        )[1]:
            return json.dumps({"passed": True, "feedback": ""}), LLMUsage()
        return (
            json.dumps({"passed": False, "feedback": "The arithmetic result is incorrect."}),
            LLMUsage(),
        )


class ToolDisputingReviewClient:
    """A reviewer model that insists its own arithmetic beats the tool."""

    async def complete(self, messages, temperature=None, model=None):
        return (
            json.dumps({
                "passed": False,
                "feedback": "The correct result is 545367, not 545267.",
                "disputes_tool_result": True,
            }),
            LLMUsage(),
        )


def _calculator_registry() -> ToolRegistry:
    # The real registry, so the real CalculatorTool computes the result.
    return ToolRegistry()


async def test_execution_405_correct_calculator_answer_is_not_rejected(caplog):
    agent_client = CalculatorAgentClient()
    review_client = RecomputingReviewClient()
    tool_calls: list[tuple] = []

    async def on_tool_call(tool_id, arguments, result, succeeded):
        tool_calls.append((tool_id, arguments, result, succeeded))

    executor = SelfReviewingExecutor(
        BaseAgent(agent_client, system_prompt="x"),
        Reviewer(review_client),
        _calculator_registry(),
        max_corrections=1,
    )
    with caplog.at_level("INFO"):
        result, _usage = await executor.run(
            [{"role": "user", "content": _EXEC_405_TASK}], on_tool_call=on_tool_call
        )

    assert "545267" in result
    # The calculator ran exactly once: no repeated identical call.
    assert agent_client.tool_requests == 1
    assert tool_calls == [
        ("calculator", {"expression": _EXEC_405_EXPRESSION}, "545267", True)
    ]
    # One review, and it saw the actual execution evidence.
    assert len(review_client.prompts) == 1
    assert _EXEC_405_EXPRESSION in review_client.prompts[0]
    messages = [record.getMessage() for record in caplog.records]
    assert "self_review_passed" in messages
    assert "self_review_failed_attempting_correction" not in messages
    assert "self_review_correction_budget_exhausted" not in messages


async def test_rejection_disputing_a_successful_tool_result_is_overridden(caplog):
    agent_client = CalculatorAgentClient()
    executor = SelfReviewingExecutor(
        BaseAgent(agent_client, system_prompt="x"),
        Reviewer(ToolDisputingReviewClient()),
        _calculator_registry(),
        max_corrections=1,
    )
    with caplog.at_level("INFO"):
        result, _usage = await executor.run([{"role": "user", "content": _EXEC_405_TASK}])

    assert "545267" in result
    assert agent_client.tool_requests == 1
    messages = [record.getMessage() for record in caplog.records]
    assert "self_review_rejection_overridden_by_tool_evidence" in messages
    assert "self_review_correction_budget_exhausted" not in messages


async def test_tool_dispute_flag_is_ignored_without_successful_tool_evidence():
    """The flag alone must not let a reviewer wave a draft through:
    with no successful tool call behind the draft, the rejection stands."""
    client = ToolDisputingReviewClient()

    no_evidence = await Reviewer(client).review("task", "draft")
    assert no_evidence.passed is False

    failed_only = await Reviewer(client).review(
        "task",
        "draft",
        tool_evidence=[
            ToolEvidence(tool_id="calculator", arguments={}, output="", succeeded=False)
        ],
    )
    assert failed_only.passed is False


async def test_evidence_backed_review_can_still_reject_for_other_reasons():
    client = FakeReviewClient({"passed": False, "feedback": "does not answer the question"})
    result = await Reviewer(client).review(
        "task",
        "draft",
        tool_evidence=[
            ToolEvidence(
                tool_id="calculator",
                arguments={"expression": "1 + 1"},
                output="2",
                succeeded=True,
            )
        ],
    )
    assert result.passed is False
    assert result.feedback == "does not answer the question"


@pytest.mark.parametrize(
    "response",
    [
        {"passed": "false", "feedback": "x"},  # verdict is not a boolean
        {"passed": 0, "feedback": "x"},
        {"passed": None, "feedback": "x"},
        {"feedback": "x"},  # no verdict at all
        {"passed": False, "feedback": ""},  # rejection that says nothing
        {"passed": False, "feedback": "   "},
        {"passed": False},
        [{"passed": False, "feedback": "x"}],  # not an object
        '```json\n{"passed": false, "feedback": "x"}\n``` and some prose',
    ],
)
async def test_ambiguous_or_malformed_verdict_is_not_trusted(response):
    client = FakeReviewClient(response if isinstance(response, str) else json.dumps(response))
    assert await Reviewer(client).review("task", "draft") is None


async def test_executor_forwards_started_hook_and_tool_events_unchanged():
    """Recording evidence must not change what the worker's
    ToolCallRecorder sees (tool_started / tool_completed pairing)."""
    events: list[tuple] = []

    class Recorder:
        async def started(self, tool_id, arguments):
            events.append(("started", tool_id))

        async def __call__(self, tool_id, arguments, result, succeeded):
            events.append(("finished", tool_id, result, succeeded))

    executor = SelfReviewingExecutor(
        BaseAgent(CalculatorAgentClient(), system_prompt="x"),
        Reviewer(RecomputingReviewClient()),
        _calculator_registry(),
        max_corrections=1,
    )
    await executor.run([{"role": "user", "content": _EXEC_405_TASK}], on_tool_call=Recorder())

    assert events == [("started", "calculator"), ("finished", "calculator", "545267", True)]
