"""Model fallback and per-model usage costing."""
from decimal import Decimal

import pytest

from app.clients.llm.base import LLMToolResponse, LLMUsage
from app.clients.llm.exceptions import ProviderError, ProviderRateLimitError, ProviderTimeoutError
from app.clients.llm.fallback_client import FallbackLLMClient
from app.core.config import get_settings, parse_model_fallbacks
from app.services.usage_service import UsageService


class ScriptedClient:
    """Fails for the models in ``failing``; otherwise answers."""

    def __init__(self, failing: dict[str, Exception]):
        self.failing = failing
        self.calls: list[str] = []

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.calls.append(model)
        if model in self.failing:
            raise self.failing[model]
        return f"answer from {model}", LLMUsage(10, 5, 15)

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.calls.append(model)
        if model in self.failing:
            raise self.failing[model]
        return LLMToolResponse(content=f"tools via {model}"), LLMUsage(7, 3, 10)


@pytest.fixture
def settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "model_fallbacks", '{"primary": ["second", "third"], "*": ["catchall"]}')
    return settings


def test_fallback_config_is_parsed_strictly():
    assert parse_model_fallbacks("") == {}
    assert parse_model_fallbacks('{"a": ["b"]}') == {"a": ["b"]}
    for bad in ('[1]', '{"a": "b"}', '{"a": [""]}', '{"a": ["b", "b"]}', 'not json',
                '{"a": ["1","2","3","4","5","6"]}'):
        with pytest.raises(ValueError):
            parse_model_fallbacks(bad)


def test_fallback_chain_resolution(settings):
    assert settings.fallbacks_for("primary") == ["second", "third"]
    assert settings.fallbacks_for("anything-else") == ["catchall"]
    assert settings.fallbacks_for("catchall") == []  # never falls back to itself


async def test_no_failure_means_no_fallback(settings):
    inner = ScriptedClient({})
    client = FallbackLLMClient(inner, settings)
    text, _ = await client.complete([], model="primary")
    assert text == "answer from primary" and inner.calls == ["primary"]
    assert client.fallback_count == 0
    assert set(client.usage_by_model) == {"primary"}


async def test_falls_back_in_order_and_accounts_usage_to_the_model_that_answered(settings):
    events = []

    async def on_fallback(failed, nxt, code):
        events.append((failed, nxt, code))

    inner = ScriptedClient(
        {"primary": ProviderTimeoutError("slow"), "second": ProviderRateLimitError("429")}
    )
    client = FallbackLLMClient(inner, settings, on_fallback=on_fallback)
    response, _ = await client.complete_with_tools([], tools=[], model="primary")
    assert response.content == "tools via third"
    assert inner.calls == ["primary", "second", "third"]
    assert events == [
        ("primary", "second", "provider_timeout"),
        ("second", "third", "provider_rate_limited"),
    ]
    assert set(client.usage_by_model) == {"third"}
    assert client.usage_by_model["third"].total_tokens == 10


async def test_all_candidates_failing_raises_the_last_error_unchanged(settings):
    last = ProviderRateLimitError("still limited")
    inner = ScriptedClient(
        {"primary": ProviderError("x"), "second": ProviderError("y"), "third": last}
    )
    client = FallbackLLMClient(inner, settings)
    with pytest.raises(ProviderRateLimitError) as raised:
        await client.complete([], model="primary")
    # Same exception type the worker's retry policy keys on.
    assert raised.value is last
    assert client.usage_by_model == {}


async def test_usage_is_costed_per_model_when_a_fallback_served(db_session, monkeypatch):
    from app.repositories.user_repository import UserRepository

    settings = get_settings()
    monkeypatch.setattr(
        settings,
        "model_pricing",
        '{"primary": {"input_per_token": 0.001, "output_per_token": 0.002},'
        ' "third": {"input_per_token": 0.01, "output_per_token": 0.02}}',
    )
    user = await UserRepository(db_session).create("fallback_cost_user", "hash")

    record = await UsageService(db_session).record_usage(
        user_id=user.id, conversation_id=None, message_id=None, model_id="primary",
        agent_id=None, input_tokens=110, output_tokens=55, total_tokens=165,
        usage_by_model={"primary": LLMUsage(10, 5, 15), "third": LLMUsage(100, 50, 150)},
    )
    # 10*0.001 + 5*0.002 = 0.02 ; 100*0.01 + 50*0.02 = 2.0
    assert Decimal(record.cost_usd) == Decimal("2.020000")
    models = record.record_metadata["models"]
    assert models["primary"]["cost_usd"] == "0.020000"
    assert models["third"]["cost_usd"] == "2.000000"
    assert record.record_metadata["pricing_status"] == "configured"

    unpriced = await UsageService(db_session).record_usage(
        user_id=user.id, conversation_id=None, message_id=None, model_id="primary",
        agent_id=None, input_tokens=1, output_tokens=1, total_tokens=2,
        usage_by_model={"mystery": LLMUsage(1, 1, 2)},
        source={"type": "workflow_run", "id": 3},
    )
    assert unpriced.record_metadata["pricing_status"] == "unconfigured"
    assert unpriced.record_metadata["source"] == {"type": "workflow_run", "id": 3}

    # Only the selected model served: the original single-model metadata shape.
    single = await UsageService(db_session).record_usage(
        user_id=user.id, conversation_id=None, message_id=None, model_id="primary",
        agent_id=None, input_tokens=10, output_tokens=5, total_tokens=15,
        usage_by_model={"primary": LLMUsage(10, 5, 15)},
    )
    assert "models" not in single.record_metadata
    assert single.cost_usd == "0.020000"


def test_model_catalog_reports_tiers_pricing_and_fallbacks(settings, monkeypatch):
    from app.agents.model_router import ModelRouter

    monkeypatch.setattr(settings, "model_for_high_complexity", "primary")
    monkeypatch.setattr(
        settings, "model_pricing", '{"primary": {"input_per_token": 0.5, "output_per_token": 1}}'
    )
    entry = next(e for e in ModelRouter(settings).catalog() if e["model_id"] == "primary")
    assert entry["tiers"] == ["high"]
    assert entry["input_per_token_usd"] == "0.5"
    assert entry["fallbacks"] == ["second", "third"]


def test_user_fallback_override_replaces_platform_chain():
    from types import SimpleNamespace

    from app.clients.llm.fallback_client import FallbackLLMClient

    settings = SimpleNamespace(openrouter_model="a", fallbacks_for=lambda m: ["platform"])
    client = FallbackLLMClient(object(), settings, fallback_override=["b", "a", "c"])
    assert client._candidates("a") == ["a", "b", "c"]
    assert FallbackLLMClient(object(), settings, fallback_override=[])._candidates(None) == ["a"]
    assert FallbackLLMClient(object(), settings)._candidates("a") == ["a", "platform"]
