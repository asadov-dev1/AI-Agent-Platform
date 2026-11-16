"""Per-model provider health: circuit state, error rate and latency.

The provider-level breaker (``openrouter`` in OpenRouterClient) answers
"is the provider reachable at all?". This registry answers the finer
question model routing needs -- "is THIS model healthy right now, and how
fast has it been?" -- so a model that keeps timing out is skipped in favour
of its fallback while the others keep serving, instead of every call
paying a timeout first.

State is per process (like the breakers it builds on): each worker learns
about a degraded model within a few calls and nothing shared can itself
fail. Nothing here is durable truth; durable performance data comes from
the run history (app/services/agent_performance_service.py).
"""
import threading
from dataclasses import dataclass

from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError, get_breaker
from app.core.exceptions import ProviderError, ProviderTimeoutError

# Exponential moving average weight for latency (newest sample).
_LATENCY_ALPHA = 0.3


@dataclass
class ModelStats:
    calls: int = 0
    failures: int = 0
    latency_ms_ewma: float | None = None
    last_error: str | None = None

    @property
    def failure_rate(self) -> float:
        return self.failures / self.calls if self.calls else 0.0


class ModelHealthRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stats: dict[str, ModelStats] = {}

    @staticmethod
    def breaker(model: str, failure_threshold: int = 5, reset_timeout: float = 30.0) -> CircuitBreaker:
        return get_breaker(f"llm_model:{model}", failure_threshold, reset_timeout)

    def is_available(self, model: str, failure_threshold: int = 5, reset_timeout: float = 30.0) -> bool:
        """True unless the model's circuit is open (a half-open circuit is
        available: the next call is its probe)."""
        return self.breaker(model, failure_threshold, reset_timeout).state != "open"

    def acquire(self, model: str, failure_threshold: int = 5, reset_timeout: float = 30.0) -> bool:
        """Reserves a call slot: False when the circuit is open (or its
        half-open probe slot is taken). Callers that get True must report
        the outcome with record_success / record_failure."""
        try:
            self.breaker(model, failure_threshold, reset_timeout).before_call()
        except CircuitOpenError:
            return False
        return True

    def record_success(self, model: str, latency_ms: float) -> None:
        self.breaker(model).record_success()
        with self._lock:
            stats = self._stats.setdefault(model, ModelStats())
            stats.calls += 1
            stats.latency_ms_ewma = (
                latency_ms
                if stats.latency_ms_ewma is None
                else _LATENCY_ALPHA * latency_ms + (1 - _LATENCY_ALPHA) * stats.latency_ms_ewma
            )

    def record_failure(self, model: str, error: ProviderError) -> None:
        """Only failures that say the MODEL/provider is unhealthy count
        against its circuit: timeouts, network errors, 5xx and a provider
        circuit that is already open (the model cannot be served either
        way; this also settles a half-open probe slot). A 4xx or a rate
        limit means the service answered."""
        status = getattr(error, "upstream_status", None)
        unhealthy = isinstance(error, ProviderTimeoutError) or (
            error.error_code in ("provider_error", "provider_circuit_open") and not (status is not None and 400 <= status < 500)
        )
        breaker = self.breaker(model)
        if unhealthy:
            breaker.record_failure()
        else:
            breaker.record_success()
        with self._lock:
            stats = self._stats.setdefault(model, ModelStats())
            stats.calls += 1
            stats.failures += 1 if unhealthy else 0
            stats.last_error = error.error_code

    def stats(self, model: str) -> ModelStats:
        with self._lock:
            current = self._stats.get(model)
            return ModelStats(**vars(current)) if current else ModelStats()

    def snapshot(self) -> list[dict]:
        with self._lock:
            items = list(self._stats.items())
        return [
            {
                "model": model,
                "state": self.breaker(model).state,
                "calls": stats.calls,
                "failure_rate": round(stats.failure_rate, 4),
                "latency_ms": None if stats.latency_ms_ewma is None else round(stats.latency_ms_ewma),
                "last_error": stats.last_error,
            }
            for model, stats in sorted(items)
        ]

    def reset(self) -> None:
        with self._lock:
            self._stats.clear()


model_health = ModelHealthRegistry()
