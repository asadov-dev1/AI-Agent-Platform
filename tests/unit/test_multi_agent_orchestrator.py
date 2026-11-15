import json

import pytest

from app.agents.multi_agent_orchestrator import MultiAgentOrchestrator, should_orchestrate
from app.agents.registry import get_agent_by_id, match_agent_ids_from_free_text
from app.agents.reviewer import Reviewer
from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskAnalysisResult, TaskCategory
from app.tools.registry import ToolRegistry



def _analysis(complexity, required_agents) -> TaskAnalysisResult:
    return TaskAnalysisResult(
        task_category=TaskCategory.coding,
        complexity=complexity,
        required_agents=required_agents,
        estimated_risk_level=RiskLevel.low,
    )


def test_match_agent_ids_from_free_text_deduplicates_and_preserves_order():
    matched = match_agent_ids_from_free_text(["research_agent", "coder", "database expert"])
    assert matched == ["research_agent", "coder_agent", "database_agent"]


def test_match_agent_ids_drops_unrecognized_labels():
    matched = match_agent_ids_from_free_text(["mystery_role", "coder"])
    assert matched == ["coder_agent"]


def test_should_orchestrate_false_for_low_complexity():
    analysis = _analysis(ComplexityLevel.low, ["coder", "research_agent"])
    assert should_orchestrate(analysis) == []


def test_should_orchestrate_false_when_only_one_agent_matches():
    analysis = _analysis(ComplexityLevel.high, ["coder", "coder"])
    assert should_orchestrate(analysis) == []


def test_should_orchestrate_true_for_high_complexity_multi_agent():
    analysis = _analysis(ComplexityLevel.high, ["research_agent", "coder", "reviewer"])
    result = should_orchestrate(analysis)
    assert result == ["research_agent", "coder_agent"]


def test_should_orchestrate_bounds_to_max_contributing_agents():
    analysis = _analysis(
        ComplexityLevel.high,
        ["coder", "research_agent", "writer", "database"],
    )
    result = should_orchestrate(analysis)
    assert len(result) <= 3


class ScriptedOrchestrationClient:
    """Each call to complete_with_tools returns the next scripted
    response -- simulates each agent's real, distinct contribution."""

    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls: list[list[dict]] = []

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.calls.append(messages)
        return LLMToolResponse(content=self._responses.pop(0)), LLMUsage()


async def test_orchestrator_runs_each_agent_in_sequence_and_synthesizes():
    from app.tools.registry import ToolRegistry

    client = ScriptedOrchestrationClient([
        "research contribution: X is true",
        "coder contribution: implement using X",
        "final synthesized answer",
    ])
    orchestrator = MultiAgentOrchestrator(client, ToolRegistry())
    primary = get_agent_by_id("coder_agent")

    result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": "build something complex"}],
        ["research_agent", "coder_agent"],
        primary,
    )

    assert result == "final synthesized answer"
    assert failed == []
    assert len(client.calls) == 3  # research + coder + synthesis

    # The coder's turn (2nd call) must have seen the research agent's
    # actual contribution as context -- proving shared task context,
    # not independent/blind contributions.
    coder_call_content = " ".join(m["content"] for m in client.calls[1])
    assert "X is true" in coder_call_content

    # The synthesis call (3rd) must reference both real contributions.
    synthesis_content = client.calls[2][1]["content"]  # index 1: after the prepended system message
    assert "research contribution: X is true" in synthesis_content
    assert "coder contribution: implement using X" in synthesis_content


async def test_orchestrator_corrects_synthesis_when_reviewer_rejects_it():
    import json

    from app.agents.reviewer import Reviewer
    from app.tools.registry import ToolRegistry

    class ScriptedReviewerClient:
        async def complete(self, messages, temperature=None, model=None):
            return json.dumps({"passed": False, "feedback": "too vague"}), LLMUsage()

    client = ScriptedOrchestrationClient([
        "research contribution",
        "coder contribution",
        "first synthesis attempt",
        "corrected synthesis after review feedback",
    ])
    reviewer = Reviewer(ScriptedReviewerClient())
    orchestrator = MultiAgentOrchestrator(client, ToolRegistry(), reviewer=reviewer)
    primary = get_agent_by_id("coder_agent")

    result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": "build something complex"}],
        ["research_agent", "coder_agent"],
        primary,
    )

    assert result == "corrected synthesis after review feedback"
    assert failed == []
    assert len(client.calls) == 4  # research + coder + synthesis + one correction


class FailingOrchestrationClient:
    """Client where the Nth call (1-indexed) raises ProviderError.
    If always_fail is True, every call raises."""

    def __init__(self, fail_call_index: int | None = None, success_response: str = "ok", always_fail: bool = False):
        self._fail_call_index = fail_call_index
        self._success_response = success_response
        self._always_fail = always_fail
        self._call_count = 0
        self.calls: list[list[dict]] = []

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self._call_count += 1
        self.calls.append(messages)
        if self._always_fail or (self._fail_call_index is not None and self._call_count == self._fail_call_index):
            from app.clients.llm.exceptions import ProviderError
            raise ProviderError(f"simulated failure on call {self._call_count}")
        return LLMToolResponse(content=self._success_response), LLMUsage()


async def test_orchestrator_continues_after_agent_failure():
    """When one agent fails, remaining agents still contribute and
    synthesis proceeds from available contributions."""
    from app.tools.registry import ToolRegistry

    # First agent (research) fails, second (coder) succeeds, synthesis succeeds
    client = FailingOrchestrationClient(fail_call_index=1, success_response="coder contribution")
    orchestrator = MultiAgentOrchestrator(client, ToolRegistry())
    primary = get_agent_by_id("coder_agent")

    result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": "build something complex"}],
        ["research_agent", "coder_agent"],
        primary,
    )

    # research_agent failed, coder_agent succeeded
    assert "research_agent" in failed
    assert "coder_agent" not in failed
    # Synthesis used coder's contribution
    assert "coder contribution" in result
    # Three calls: failed research + coder + synthesis
    assert len(client.calls) == 3


async def test_orchestrator_all_agents_fail():
    """When every agent fails, final_answer is empty and all IDs
    are in failed_agent_ids."""
    from app.tools.registry import ToolRegistry

    client = FailingOrchestrationClient(always_fail=True)
    orchestrator = MultiAgentOrchestrator(client, ToolRegistry())
    primary = get_agent_by_id("coder_agent")

    result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": "build something complex"}],
        ["research_agent", "coder_agent"],
        primary,
    )

    assert result == ""
    assert "research_agent" in failed
    assert "coder_agent" in failed
    assert len(failed) == 2


# --- Regression: tool evidence on the synthesis review ---------------
# Same defect as live execution 405 (see test_self_review.py), on the
# multi-agent path: a contributing agent's calculator call returned the
# correct result, but the synthesis reviewer was shown only the request
# and the synthesized text, so it could only "check" the figure by
# recomputing it -- and rejected a correct answer.

_EXPRESSION = "739 * 738 - 115"  # == 545267
_TOOL_TASK = f"Research and compute {_EXPRESSION}. Use the calculator."


class ToolBackedOrchestrationClient:
    """Agents that are offered the calculator call it once and report
    what it returned; agents without it (research_agent) and the
    synthesis pass answer in text. Any correction request is answered
    with a recognisably different text."""

    def __init__(self):
        self.tool_requests = 0
        self.correction_requests = 0

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        last = messages[-1]
        if last["role"] == "tool":
            return LLMToolResponse(content=f"The result is {last['content']}."), LLMUsage()
        if "needs correction" in last["content"]:
            self.correction_requests += 1
            return LLMToolResponse(content="needlessly corrected synthesis"), LLMUsage()
        if "synthesizing a final answer" in last["content"]:
            return LLMToolResponse(content="Combined answer: the result is 545267."), LLMUsage()
        offered = {tool["function"]["name"] for tool in tools}
        if "calculator" in offered:
            self.tool_requests += 1
            call = ToolCall(
                id=f"call_{self.tool_requests}",
                tool_id="calculator",
                arguments={"expression": _EXPRESSION},
            )
            return LLMToolResponse(tool_calls=[call]), LLMUsage()
        return LLMToolResponse(content="research contribution: no computation done"), LLMUsage()


class RecomputingSynthesisReviewClient:
    """A reviewer model that cannot do the arithmetic itself: it
    rejects the figure unless a tool execution record backs it."""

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


class EvidenceDroppingReviewer(Reviewer):
    """The pre-fix behaviour: the synthesis review call carried no
    tool evidence."""

    async def review(self, task, draft, tool_evidence=None):
        return await super().review(task, draft)


async def _run_tool_backed_orchestration(reviewer, on_tool_call=None):
    client = ToolBackedOrchestrationClient()
    orchestrator = MultiAgentOrchestrator(client, ToolRegistry(), reviewer=reviewer)
    result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": _TOOL_TASK}],
        ["research_agent", "coder_agent"],
        get_agent_by_id("research_agent"),
        on_tool_call=on_tool_call,
    )
    assert failed == []
    return client, result


async def test_correct_tool_backed_synthesis_is_rejected_when_evidence_is_absent():
    review_client = RecomputingSynthesisReviewClient()
    client, result = await _run_tool_backed_orchestration(
        EvidenceDroppingReviewer(review_client)
    )

    # The correct answer was thrown away for a pointless correction.
    assert len(review_client.prompts) == 1
    assert "Tool execution record" not in review_client.prompts[0]
    assert client.correction_requests == 1
    assert result == "needlessly corrected synthesis"


async def test_correct_tool_backed_synthesis_is_accepted_when_evidence_is_supplied():
    review_client = RecomputingSynthesisReviewClient()
    events: list[tuple] = []

    class WorkerRecorder:
        async def started(self, tool_id, arguments):
            events.append(("started", tool_id))

        async def __call__(self, tool_id, arguments, result, succeeded):
            events.append(("finished", tool_id, result, succeeded))

    client, result = await _run_tool_backed_orchestration(
        Reviewer(review_client), on_tool_call=WorkerRecorder()
    )

    assert result == "Combined answer: the result is 545267."
    assert client.correction_requests == 0
    assert client.tool_requests == 1
    # One review, and it saw the contributing agent's execution record.
    assert len(review_client.prompts) == 1
    record = review_client.prompts[0].split("Tool execution record", 1)[1]
    assert _EXPRESSION in record
    assert "545267" in record
    # Recording evidence did not change what the worker's callback sees.
    assert events == [("started", "calculator"), ("finished", "calculator", "545267", True)]


async def test_synthesis_review_gets_no_evidence_from_failed_tools_or_failed_agents():
    """Only successful calls behind a collected contribution count: a
    failed call, and the calls of an agent that then crashed, must not
    reach the reviewer as evidence."""
    seen: list[list] = []

    class CapturingReviewer(Reviewer):
        async def review(self, task, draft, tool_evidence=None):
            seen.append(list(tool_evidence or []))
            return await super().review(task, draft, tool_evidence=tool_evidence)

    class Client:
        def __init__(self):
            self.turn = 0

        async def complete_with_tools(self, messages, tools, temperature=None, model=None):
            last = messages[-1]
            if "synthesizing a final answer" in last["content"]:
                return LLMToolResponse(content="synthesis"), LLMUsage()
            offered = {tool["function"]["name"] for tool in tools}
            if last["role"] == "tool":
                if "calculator" in offered:
                    # coder_agent: its tool call ran, then the agent crashed.
                    raise RuntimeError("agent crashed after its tool call")
                return LLMToolResponse(content="research contribution"), LLMUsage()
            self.turn += 1
            if "calculator" in offered:
                call = ToolCall(id="c1", tool_id="calculator", arguments={"expression": "1 + 1"})
            else:
                # research_agent asks for a tool it is not permitted to use.
                call = ToolCall(id="r1", tool_id="calculator", arguments={"expression": "2 + 2"})
            return LLMToolResponse(tool_calls=[call]), LLMUsage()

    review_client = RecomputingSynthesisReviewClient()
    orchestrator = MultiAgentOrchestrator(
        Client(), ToolRegistry(), reviewer=CapturingReviewer(review_client)
    )
    _result, failed, _usage = await orchestrator.run(
        [{"role": "user", "content": "task"}],
        ["research_agent", "coder_agent"],
        get_agent_by_id("research_agent"),
    )

    assert failed == ["coder_agent"]
    assert seen == [[]]
    assert "Tool execution record" not in review_client.prompts[0]
