"""Phase 16: per-model circuit breaking in the fallback client and the
adaptive model router."""
import pytest

from app.agents.adaptive_router import AdaptiveModelRouter, task_type_for_agent
from app.clients.llm.base import LLMUsage
from app.clients.llm.exceptions import ProviderCircuitOpenError, ProviderError, ProviderRateLimitError
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.model_health import ModelHealthRegistry, model_health
from app.core.config import get_settings
from app.schemas.task_analysis import ComplexityLevel


class Scripted:
    def __init__(self, failing):
        self.failing = failing
        self.calls = []

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.calls.append(model)
        if model in self.failing:
            raise self.failing[model]
        return f"ok:{model}", LLMUsage(1, 1, 2)


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "model_fallbacks", '{"a": ["b"]}')
    monkeypatch.setattr(s, "circuit_failure_threshold", 2)
    return s


async def test_open_model_circuit_is_skipped_without_a_call(settings):
    inner = Scripted({"a": ProviderError("boom")})
    events = []

    async def listener(failed, nxt, code):
        events.append((failed, nxt, code))

    client = FallbackLLMClient(inner, settings, on_fallback=listener)
    for _ in range(2):  # trips a's circuit (threshold 2)
        assert (await client.complete([], model="a"))[0] == "ok:b"
    inner.calls.clear()
    text, _ = await client.complete([], model="a")
    assert text == "ok:b" and inner.calls == ["b"]  # a never attempted
    assert events[-1] == ("a", "b", "model_circuit_open")
    assert model_health.snapshot()[0]["model"] in {"a", "b"}


async def test_all_circuits_open_fails_fast_as_transient(settings):
    inner = Scripted({"a": ProviderError("x"), "b": ProviderError("y")})
    client = FallbackLLMClient(inner, settings)
    for _ in range(2):
        with pytest.raises(ProviderError):
            await client.complete([], model="a")
    inner.calls.clear()
    with pytest.raises(ProviderCircuitOpenError):
        await client.complete([], model="a")
    assert inner.calls == []


async def test_rate_limit_does_not_trip_the_model_circuit(settings):
    inner = Scripted({"a": ProviderRateLimitError("slow down")})
    client = FallbackLLMClient(inner, settings)
    for _ in range(4):
        assert (await client.complete([], model="a"))[0] == "ok:b"
    assert model_health.is_available("a", 2, 30)


def test_registry_tracks_latency_and_failure_rate():
    reg = ModelHealthRegistry()
    reg.record_success("m", 100)
    reg.record_success("m", 200)
    reg.record_failure("m", ProviderError("down"))
    stats = reg.stats("m")
    assert stats.calls == 3 and round(stats.failure_rate, 2) == 0.33
    assert 100 < stats.latency_ms_ewma < 200


@pytest.fixture
def routed(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "model_for_low_complexity", "cheap")
    monkeypatch.setattr(s, "model_for_medium_complexity", "mid")
    monkeypatch.setattr(s, "model_for_high_complexity", "strong")
    monkeypatch.setattr(s, "openrouter_model", "mid")
    monkeypatch.setattr(s, "allowed_models_extra", "")
    monkeypatch.setattr(s, "groq_api_key", "")
    monkeypatch.setattr(
        s, "model_pricing",
        '{"cheap": {"input_per_token": 0.000001, "output_per_token": 0.000001},'
        ' "mid": {"input_per_token": 0.000005, "output_per_token": 0.000005},'
        ' "strong": {"input_per_token": 0.00002, "output_per_token": 0.00002}}',
    )
    return s


def test_single_model_is_not_routed(monkeypatch):
    s = get_settings()
    for field in ("model_for_low_complexity", "model_for_medium_complexity", "model_for_high_complexity", "openrouter_model"):
        monkeypatch.setattr(s, field, "only")
    monkeypatch.setattr(s, "allowed_models_extra", "")
    monkeypatch.setattr(s, "groq_api_key", "")
    decision = AdaptiveModelRouter(s).choose(task_type="coding")
    assert decision.model == "only" and not decision.routed


def test_task_type_and_complexity_shift_the_choice(routed):
    router = AdaptiveModelRouter(routed)
    assert router.choose(task_type="coding", complexity=ComplexityLevel.high).model == "strong"
    assert router.choose(task_type="general", complexity=ComplexityLevel.low).model == "cheap"
    assert task_type_for_agent("coder_agent") == "coding" and task_type_for_agent("x") == "general"


def test_unavailable_model_is_excluded_and_latency_matters(routed):
    health = ModelHealthRegistry()
    for _ in range(routed.circuit_failure_threshold):
        health.record_failure("strong", ProviderError("down"))
    decision = AdaptiveModelRouter(routed, health).choose(task_type="coding", complexity=ComplexityLevel.high)
    assert decision.model != "strong" and "unavailable" in decision.reason

    fast = ModelHealthRegistry()
    fast.record_success("cheap", 50)
    fast.record_success("mid", 5000)
    fast.record_success("strong", 5000)
    assert AdaptiveModelRouter(routed, fast).choose(task_type="general", complexity=ComplexityLevel.medium).model == "cheap"


def test_measured_quality_overrides_the_prior(routed):
    quality = {"strong": (0.2, 50), "mid": (0.95, 50), "cheap": (0.3, 50)}
    decision = AdaptiveModelRouter(routed, ModelHealthRegistry(), quality).choose(
        task_type="research", complexity=ComplexityLevel.high
    )
    assert decision.model == "mid"
    # too few samples -> the prior still rules
    sparse = {"mid": (1.0, 2)}
    assert AdaptiveModelRouter(routed, ModelHealthRegistry(), sparse).choose(
        task_type="coding", complexity=ComplexityLevel.high
    ).model == "strong"
