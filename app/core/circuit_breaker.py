"""Circuit breaker for outbound dependencies (LLM provider, payment provider).

closed    -> calls flow; ``failure_threshold`` CONSECUTIVE failures open it.
open      -> calls fail fast (CircuitOpenError) for ``reset_timeout`` seconds,
             so a dead dependency is not hammered and workers do not pile up
             on socket timeouts.
half_open -> after the timeout exactly ``half_open_max_calls`` probe calls are
             let through; one success closes the circuit, one failure re-opens it.

State is per process and guarded by a lock (the Celery threads pool shares one
process, and each thread has its own event loop). Per-process state is the
intended trade-off: each replica discovers an outage independently within a
few calls, with no shared-state dependency that could itself fail.

Only failures that indicate the DEPENDENCY is unhealthy (timeouts, network
errors, 5xx) should be recorded; a 4xx caused by the caller's request must not
trip the breaker -- callers decide what to record.
"""
import threading
import time
from typing import Callable

from app.core.logging import get_logger
from app.core.metrics import CIRCUIT_STATE, CIRCUIT_TRANSITIONS

logger = get_logger(__name__)

CLOSED, HALF_OPEN, OPEN = "closed", "half_open", "open"
_STATE_VALUE = {CLOSED: 0, HALF_OPEN: 1, OPEN: 2}


class CircuitOpenError(Exception):
    def __init__(self, name: str, retry_after: float):
        super().__init__(f"circuit '{name}' is open")
        self.name = name
        self.retry_after = max(0.0, retry_after)


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        reset_timeout: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ):
        if failure_threshold < 1 or reset_timeout <= 0 or half_open_max_calls < 1:
            raise ValueError("invalid circuit breaker configuration")
        self.name = name
        self._threshold = failure_threshold
        self._reset_timeout = reset_timeout
        self._half_open_max = half_open_max_calls
        self._clock = clock
        self._lock = threading.Lock()
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probes = 0
        CIRCUIT_STATE.labels(name).set(0)

    @property
    def state(self) -> str:
        with self._lock:
            return self._effective_state()

    def _effective_state(self) -> str:
        if self._state == OPEN and self._clock() - self._opened_at >= self._reset_timeout:
            self._transition(HALF_OPEN)
            self._probes = 0
        return self._state

    def _transition(self, new_state: str) -> None:
        if self._state == new_state:
            return
        logger.warning(
            "circuit_breaker_transition",
            extra={"circuit": self.name, "from_state": self._state, "to_state": new_state},
        )
        self._state = new_state
        CIRCUIT_STATE.labels(self.name).set(_STATE_VALUE[new_state])
        CIRCUIT_TRANSITIONS.labels(self.name, new_state).inc()

    def before_call(self) -> None:
        """Raises CircuitOpenError when the call must not be attempted."""
        with self._lock:
            state = self._effective_state()
            if state == OPEN:
                raise CircuitOpenError(self.name, self._reset_timeout - (self._clock() - self._opened_at))
            if state == HALF_OPEN:
                if self._probes >= self._half_open_max:
                    raise CircuitOpenError(self.name, 1.0)
                self._probes += 1

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            if self._state != CLOSED:
                self._transition(CLOSED)

    def record_failure(self) -> None:
        with self._lock:
            if self._state == HALF_OPEN:
                self._opened_at = self._clock()
                self._transition(OPEN)
                return
            self._failures += 1
            if self._state == CLOSED and self._failures >= self._threshold:
                self._opened_at = self._clock()
                self._transition(OPEN)

    def snapshot(self) -> dict:
        with self._lock:
            return {"name": self.name, "state": self._effective_state(), "consecutive_failures": self._failures}


_registry: dict[str, CircuitBreaker] = {}
_registry_lock = threading.Lock()


def get_breaker(name: str, failure_threshold: int = 5, reset_timeout: float = 30.0) -> CircuitBreaker:
    with _registry_lock:
        breaker = _registry.get(name)
        if breaker is None:
            breaker = _registry[name] = CircuitBreaker(name, failure_threshold, reset_timeout)
        return breaker


def all_breakers() -> list[dict]:
    with _registry_lock:
        return [b.snapshot() for b in _registry.values()]


def reset_breakers_for_tests() -> None:
    with _registry_lock:
        _registry.clear()
