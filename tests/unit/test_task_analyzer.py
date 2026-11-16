import json

import pytest

from app.agents.task_analyzer import TaskAnalyzer, TaskAnalysisError
from app.clients.llm.exceptions import ProviderError
from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskCategory
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


class FakeLLMClient:
    """Returns a canned response instead of calling a real provider."""

    def __init__(self, response: dict | str | None = None, raise_error: bool = False):
        self._response = response if isinstance(response, str) else json.dumps(response or {})
        self._raise_error = raise_error

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        if self._raise_error:
            raise ProviderError("simulated provider failure")
        return self._response, LLMUsage()


async def test_simple_coding_task():
    fake = FakeLLMClient({
        "task_category": "coding",
        "complexity": "low",
        "required_agents": ["coder"],
        "required_tools": ["code_editor"],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Write the function", "Test it"],
    })
    result = await TaskAnalyzer(fake).analyze("Write a Python function that reverses a string")
    assert result.task_category == TaskCategory.coding
    assert result.complexity == ComplexityLevel.low


async def test_research_task():
    fake = FakeLLMClient({
        "task_category": "research",
        "complexity": "medium",
        "required_agents": ["research_agent"],
        "required_tools": ["web_search"],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Search sources", "Summarize findings"],
    })
    result = await TaskAnalyzer(fake).analyze("Find recent papers on transformer efficiency")
    assert result.task_category == TaskCategory.research
    assert "web_search" in result.required_tools


async def test_writing_task():
    fake = FakeLLMClient({
        "task_category": "writing",
        "complexity": "low",
        "required_agents": ["writer_agent"],
        "required_tools": [],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Draft the post", "Proofread"],
    })
    result = await TaskAnalyzer(fake).analyze("Write a short blog post about coffee")
    assert result.task_category == TaskCategory.writing


async def test_complex_multistep_task():
    fake = FakeLLMClient({
        "task_category": "coding",
        "complexity": "high",
        "required_agents": ["research_agent", "coder", "security_agent", "reviewer"],
        "required_tools": ["web_search", "code_editor", "test_runner"],
        "estimated_risk_level": "high",
        "suggested_execution_steps": [
            "Research authentication best practices",
            "Design the schema",
            "Implement the auth flow",
            "Write tests",
            "Security review",
        ],
    })
    result = await TaskAnalyzer(fake).analyze(
        "Build a secure multi-tenant authentication system with audit logging"
    )
    assert result.complexity == ComplexityLevel.high
    assert result.estimated_risk_level == RiskLevel.high
    assert len(result.suggested_execution_steps) >= 3


async def test_general_simple_question():
    fake = FakeLLMClient({
        "task_category": "general",
        "complexity": "low",
        "required_agents": [],
        "required_tools": [],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Answer directly"],
    })
    result = await TaskAnalyzer(fake).analyze("What is the capital of France?")
    assert result.task_category == TaskCategory.general
    assert result.complexity == ComplexityLevel.low


async def test_malformed_json_raises_task_analysis_error():
    fake = FakeLLMClient("this is not valid json")
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(fake).analyze("anything")


async def test_invalid_schema_raises_task_analysis_error():
    fake = FakeLLMClient({"task_category": "not_a_real_category", "complexity": "low"})
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(fake).analyze("anything")


async def test_provider_failure_raises_task_analysis_error():
    fake = FakeLLMClient(raise_error=True)
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(fake).analyze("anything")


async def test_analyzer_requests_deterministic_temperature():
    """The analyzer must request temperature=0.0 -- structured
    extraction needs consistency, not creativity."""
    captured = {}

    class CapturingClient:
        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            captured["temperature"] = temperature
            return json.dumps({
                "task_category": "general",
                "complexity": "low",
                "estimated_risk_level": "low",
            }), LLMUsage()

    await TaskAnalyzer(CapturingClient()).analyze("anything")
    assert captured["temperature"] == 0.0
async def test_json_code_fence_is_accepted():
    payload = {
        "task_category": "coding",
        "complexity": "low",
        "required_agents": ["coder"],
        "required_tools": ["code_editor"],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Implement", "Test"],
    }
    fake = FakeLLMClient(f"```json\n{json.dumps(payload)}\n```")

    result = await TaskAnalyzer(fake).analyze("Write a Python function")

    assert result.task_category == TaskCategory.coding
    assert result.complexity == ComplexityLevel.low


async def test_generic_code_fence_is_accepted():
    payload = {
        "task_category": "general",
        "complexity": "low",
        "required_agents": [],
        "required_tools": [],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Answer directly"],
    }
    fake = FakeLLMClient(f"```\n{json.dumps(payload)}\n```")

    result = await TaskAnalyzer(fake).analyze("What is Python?")

    assert result.task_category == TaskCategory.general


# --- Bounded, concise, fail-closed analysis ---

_VALID_VERDICT = {
    "task_category": "general",
    "complexity": "low",
    "required_agents": [],
    "required_tools": [],
    "estimated_risk_level": "low",
    "suggested_execution_steps": ["Answer directly"],
}


class RecordingClient:
    def __init__(self, response: str | None = None, error: Exception | None = None):
        self._response = json.dumps(_VALID_VERDICT) if response is None else response
        self._error = error
        self.kwargs: dict = {}

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.kwargs = {
            "temperature": temperature,
            "model": model,
            "max_tokens": max_tokens,
        }
        self.prompt = messages[0]["content"]
        if self._error is not None:
            raise self._error
        return self._response, LLMUsage()


async def test_analyzer_sends_configured_model_and_output_token_cap():
    client = RecordingClient()
    result = await TaskAnalyzer(
        client, model="vendor/analysis-model", max_tokens=321
    ).analyze("What is the capital of France?")

    assert result.complexity == ComplexityLevel.low
    assert client.kwargs == {
        "temperature": 0.0,
        "model": "vendor/analysis-model",
        "max_tokens": 321,
    }


async def test_analyzer_always_caps_output_even_with_defaults():
    client = RecordingClient()
    await TaskAnalyzer(client).analyze("anything")
    assert isinstance(client.kwargs["max_tokens"], int)
    assert 0 < client.kwargs["max_tokens"] <= 1000


async def test_analyzer_prompt_demands_concise_json_only():
    client = RecordingClient()
    await TaskAnalyzer(client).analyze("anything")
    assert "ONLY a compact JSON object" in client.prompt
    assert "no prose" in client.prompt


async def test_truncated_verdict_is_rejected_not_guessed():
    """What a max_tokens cut-off looks like: valid JSON prefix, no end.
    Must fail closed -- never be read as a low-complexity result."""
    truncated = json.dumps(_VALID_VERDICT)[:-25]
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(RecordingClient(truncated)).analyze("anything")


async def test_oversized_response_is_rejected_even_if_it_is_valid_json():
    """A provider that ignores max_tokens must not get an arbitrarily
    large verdict parsed and persisted."""
    oversized = dict(_VALID_VERDICT)
    oversized["suggested_execution_steps"] = ["step " + "x" * 200] * 50
    raw = json.dumps(oversized)
    assert len(raw) > 100 * 8

    with pytest.raises(TaskAnalysisError) as excinfo:
        await TaskAnalyzer(RecordingClient(raw), max_tokens=100).analyze("anything")
    assert "size limit" in str(excinfo.value)


async def test_valid_verdict_wrapped_in_prose_is_rejected():
    raw = "Sure! Here is the analysis:\n" + json.dumps(_VALID_VERDICT)
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(RecordingClient(raw)).analyze("anything")


async def test_ambiguous_complexity_is_rejected():
    for bad in ("low|medium", "", None, "LOW-ish"):
        verdict = dict(_VALID_VERDICT, complexity=bad)
        with pytest.raises(TaskAnalysisError):
            await TaskAnalyzer(RecordingClient(json.dumps(verdict))).analyze("x")


async def test_missing_complexity_is_rejected():
    verdict = {k: v for k, v in _VALID_VERDICT.items() if k != "complexity"}
    with pytest.raises(TaskAnalysisError):
        await TaskAnalyzer(RecordingClient(json.dumps(verdict))).analyze("x")


async def test_provider_timeout_raises_task_analysis_error():
    from app.clients.llm.exceptions import ProviderTimeoutError

    client = RecordingClient(error=ProviderTimeoutError("deadline"))
    with pytest.raises(TaskAnalysisError) as excinfo:
        await TaskAnalyzer(client).analyze("anything")
    assert isinstance(excinfo.value.__cause__, ProviderTimeoutError)


async def test_parse_error_message_does_not_echo_model_output():
    secret_looking = "MODEL-OUTPUT-SHOULD-NOT-LEAK"
    with pytest.raises(TaskAnalysisError) as excinfo:
        await TaskAnalyzer(RecordingClient(secret_looking)).analyze("anything")
    assert secret_looking not in str(excinfo.value)


def test_analysis_model_defaults_to_low_complexity_tier_and_is_overridable():
    from app.core.config import get_settings

    base = get_settings()
    unset = base.model_copy(update={"task_analysis_model": "  "})
    assert unset.resolved_task_analysis_model == base.model_for_low_complexity
    explicit = base.model_copy(update={"task_analysis_model": "vendor/fast"})
    assert explicit.resolved_task_analysis_model == "vendor/fast"


def test_chat_route_wires_analysis_model_cap_and_deadline(monkeypatch):
    """The production composition (app/services/chat_factory.py) must actually
    pass the configured model, token cap and tighter deadline."""
    import inspect

    from app.services import chat_factory as chat_route

    source = inspect.getsource(chat_route.build_chat_service)
    assert "resolved_task_analysis_model" in source
    assert "task_analysis_max_tokens" in source
    assert "task_analysis_timeout_seconds" in source
