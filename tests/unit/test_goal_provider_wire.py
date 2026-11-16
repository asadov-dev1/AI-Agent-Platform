"""Planner and critic over the real OpenAI-compatible wire format.

The scripted-LLM tests prove orchestration; these prove the provider
integration itself: the planner and the multi-model critic go through the
real ``OpenRouterClient._post`` (HTTP request building, auth header,
response parsing) with only the network replaced by an httpx
MockTransport -- including a critic on a *different* endpoint with its own
key, and the fallback when that endpoint fails.
"""
import json
from unittest.mock import patch

import httpx
import pytest

from app.agents.critic import CriticPanel
from app.agents.merger import Merger
from app.agents.planner import Planner
from app.agents.registry import list_builtin_agents
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.schemas.review import ToolEvidence

pytestmark = [pytest.mark.asyncio, pytest.mark.real_openrouter_post]

PRIMARY = "https://primary.example/api/v1/chat/completions"
CRITIC = "https://critic.example/v1/chat/completions"

_REAL_CLIENT = httpx.AsyncClient


def _chat(content: str, tokens=(11, 7)) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {
                "prompt_tokens": tokens[0],
                "completion_tokens": tokens[1],
                "total_tokens": sum(tokens),
            },
        },
    )


class Wire:
    """Records every request and answers by host from a script."""

    def __init__(self, handlers):
        self.requests: list[httpx.Request] = []
        self._handlers = handlers

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handlers[request.url.host](request)

    def patch(self):
        return patch(
            "httpx.AsyncClient",
            side_effect=lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(self)),
        )

    def to(self, host):
        return [r for r in self.requests if r.url.host == host]


def _settings(**extra):
    return get_settings().model_copy(
        update={
            "openrouter_api_key": "primary-key",
            "openrouter_base_url": PRIMARY,
            "model_fallbacks": "{}",
            **extra,
        }
    )


PLAN = {
    "rationale": "one step",
    "steps": [
        {"id": "answer", "name": "Answer", "agent_id": "general_agent", "agent_reason": "simple",
         "prompt": "Do {{input}}", "depends_on": [], "review": None},
    ],
}


async def test_planner_makes_a_real_provider_request_and_parses_the_plan():
    settings = _settings()
    wire = Wire({"primary.example": lambda r: _chat(json.dumps(PLAN), (200, 80))})
    llm = FallbackLLMClient(OpenRouterClient(settings), settings)
    with wire.patch():
        plan = await Planner(llm, model="planner/model-x").plan(
            "Do the thing", list_builtin_agents(), max_steps=5, max_revisions=1
        )
    assert [s["id"] for s in plan.definition["steps"]] == ["answer"]
    assert plan.usage.total_tokens == 280
    (request,) = wire.requests
    body = json.loads(request.content)
    assert request.headers["authorization"] == "Bearer primary-key"
    assert body["model"] == "planner/model-x" and body["temperature"] == 0.0
    assert "planning engine" in body["messages"][0]["content"]
    assert llm.usage_by_model["planner/model-x"].total_tokens == 280


async def test_separate_critic_provider_gets_its_own_key_and_fresh_context():
    settings = _settings(
        goal_critic_base_url=CRITIC,
        goal_critic_api_key="critic-key",
        goal_critic_model="critic/judge",
    )
    wire = Wire({
        "primary.example": lambda r: _chat("unused"),
        "critic.example": lambda r: _chat(json.dumps({"passed": True, "feedback": ""})),
    })
    primary = FallbackLLMClient(OpenRouterClient(settings), settings)
    panel = CriticPanel(settings, primary, model=None, default_model="exec/model")
    with wire.patch():
        outcome = await panel.review(
            task="Compute 2+2",
            draft="4",
            tool_evidence=[ToolEvidence(tool_id="calculator", arguments={"e": "2+2"}, output="4", succeeded=True)],
        )
    assert outcome.verdict is not None and outcome.verdict.passed
    assert outcome.source == "critic" and outcome.model == "critic/judge"
    assert wire.to("primary.example") == []  # the executors' provider is never contacted
    (request,) = wire.to("critic.example")
    assert request.headers["authorization"] == "Bearer critic-key"
    assert "primary-key" not in request.headers["authorization"]
    sent = json.loads(request.content)
    assert sent["model"] == "critic/judge"
    # fresh context: one single-turn prompt holding only task, draft, evidence
    assert len(sent["messages"]) == 1 and "Compute 2+2" in sent["messages"][0]["content"]
    assert panel.usage_clients[0].usage_by_model["critic/judge"].total_tokens == 18


async def test_critic_outage_falls_back_to_the_primary_provider_and_is_labelled():
    settings = _settings(
        goal_critic_base_url=CRITIC,
        goal_critic_api_key="critic-key",
        goal_critic_model="critic/judge",
        goal_critic_fallback_model="exec/fallback",
    )
    wire = Wire({
        "primary.example": lambda r: _chat(json.dumps({"passed": False, "feedback": "missing source"})),
        "critic.example": lambda r: httpx.Response(503, json={"error": "down"}),
    })
    primary = FallbackLLMClient(OpenRouterClient(settings), settings)
    panel = CriticPanel(settings, primary, model=None, default_model="exec/model")
    with wire.patch():
        outcome = await panel.review(task="t", draft="d", tool_evidence=[])
    assert outcome.source == "fallback" and outcome.model == "exec/fallback"
    assert outcome.verdict is not None and not outcome.verdict.passed
    assert outcome.note == "critic unavailable (provider); fallback model answered"
    assert json.loads(wire.to("primary.example")[0].content)["model"] == "exec/fallback"


async def test_review_is_skipped_not_failed_when_critic_and_fallback_are_down():
    settings = _settings(goal_critic_base_url=CRITIC, goal_critic_api_key="critic-key", goal_critic_model="critic/judge")
    down = lambda r: httpx.Response(500, json={})  # noqa: E731
    wire = Wire({"primary.example": down, "critic.example": down})
    primary = FallbackLLMClient(OpenRouterClient(settings), settings)
    panel = CriticPanel(settings, primary, model=None, default_model="exec/model")
    with wire.patch():
        outcome = await panel.review(task="t", draft="d", tool_evidence=[])
    assert outcome.verdict is None and outcome.source == "fallback"
    assert "review skipped" in outcome.note


async def test_critic_model_on_the_primary_provider_uses_the_per_run_model():
    settings = _settings()
    wire = Wire({"primary.example": lambda r: _chat(json.dumps({"passed": True, "feedback": ""}))})
    primary = FallbackLLMClient(OpenRouterClient(settings), settings)
    panel = CriticPanel(settings, primary, model="other/critic", default_model="exec/model")
    with wire.patch():
        outcome = await panel.review(task="t", draft="d", tool_evidence=[])
    assert outcome.source == "critic" and outcome.verdict.passed
    assert json.loads(wire.requests[0].content)["model"] == "other/critic"
    assert panel.usage_clients == []  # same provider: usage is on the primary client


async def test_merger_resolves_conflicts_from_evidence_over_the_wire():
    settings = _settings()
    merged = {
        "output": "The total is 42.",
        "conflicts": [{"topic": "total", "resolution": "42", "basis": "evidence", "branches": ["a", "b"]},
                      {"topic": "x", "resolution": "?", "basis": "guess"}],
    }
    wire = Wire({"primary.example": lambda r: _chat(json.dumps(merged))})
    llm = FallbackLLMClient(OpenRouterClient(settings), settings)
    branches = [
        {"id": "a", "output": "total 41", "evidence": [{"tool_id": "calculator", "succeeded": True, "output": "42"}]},
        {"id": "b", "output": "total 42", "evidence": []},
    ]
    with wire.patch():
        result = await Merger(llm).merge("sum it", branches)
    assert result.output == "The total is 42."
    assert [c["basis"] for c in result.conflicts] == ["evidence", "unresolved"]
    prompt = json.loads(wire.requests[0].content)["messages"][0]["content"]
    assert '"tool": "calculator"' in prompt and "authoritative" in prompt


async def test_merger_returns_none_on_unusable_output():
    settings = _settings()
    wire = Wire({"primary.example": lambda r: _chat("not json")})
    llm = FallbackLLMClient(OpenRouterClient(settings), settings)
    with wire.patch():
        assert await Merger(llm).merge("g", [{"id": "a", "output": "x"}]) is None


def test_critic_endpoint_requires_its_own_key():
    from pydantic import ValidationError

    from app.core.config import Settings

    base = get_settings().model_dump()
    with pytest.raises(ValidationError, match="GOAL_CRITIC_API_KEY"):
        Settings.model_validate({**base, "goal_critic_base_url": CRITIC, "goal_critic_api_key": None})
    with pytest.raises(ValidationError, match="GOAL_CRITIC_BASE_URL"):
        Settings.model_validate({**base, "goal_critic_base_url": None, "goal_critic_api_key": "k"})
