"""Strict LLM-provider isolation for the test suite.

``OpenRouterClient._post`` and ``OpenRouterClient._stream`` (streaming
requests) are the only HTTP exit points to the live provider. ``tests/conftest.py`` installs :class:`ProviderCallRecorder`
over it for every test, so that a test which reaches the provider
without scripting it

* never opens a network connection or sends the real API key, and
* FAILS at teardown, naming each unexpected call.

The replacement still raises ``ProviderError`` so production code takes
its normal provider-failure path instead of hanging -- but because some
production paths deliberately swallow that error (``Reviewer.review``
falls back to the unreviewed draft), raising alone would let such a test
pass silently. Recording the call and failing at teardown closes that
gap.

The only opt-out is the ``real_openrouter_post`` marker, and it is
honoured only in the test modules listed in ``REAL_POST_ALLOWED_MODULES``
(tests of ``_post`` itself, which substitute the HTTP transport).
"""
from dataclasses import dataclass, field

import pytest

from app.clients.llm.exceptions import ProviderError

REAL_POST_MARKER = "real_openrouter_post"

# Paths relative to the pytest rootdir. Keep this list minimal: every
# entry is a module trusted to exercise the real ``_post`` safely.
REAL_POST_ALLOWED_MODULES = frozenset(
    {
        "tests/unit/test_openrouter_client_usage_logging.py",
        "tests/unit/test_goal_provider_wire.py",
        "tests/unit/test_openrouter_streaming.py",
    }
)


@dataclass
class ProviderCallRecorder:
    calls: list[str] = field(default_factory=list)

    def describe(self, payload: object) -> str:
        """A diagnostic summary that never includes message content,
        headers, or credentials."""
        if not isinstance(payload, dict):
            return f"payload type={type(payload).__name__}"
        messages = payload.get("messages")
        roles = (
            [m.get("role") for m in messages if isinstance(m, dict)]
            if isinstance(messages, list)
            else None
        )
        return (
            f"model={payload.get('model')!r} message_roles={roles} "
            f"tools={'yes' if payload.get('tools') else 'no'}"
        )

    def make_blocked_post(self):
        recorder = self

        async def _blocked_post(self, payload: dict) -> dict:
            recorder.calls.append(recorder.describe(payload))
            raise ProviderError(
                "live LLM provider calls are disabled in tests "
                "(tests/llm_provider_guard.py)"
            )

        return _blocked_post

    def make_blocked_stream(self):
        recorder = self

        async def _blocked_stream(self, payload: dict, on_text) -> dict:
            recorder.calls.append("stream " + recorder.describe(payload))
            raise ProviderError(
                "live LLM provider calls are disabled in tests "
                "(tests/llm_provider_guard.py)"
            )

        return _blocked_stream

    def assert_no_unexpected_calls(self, nodeid: str) -> None:
        if not self.calls:
            return
        listing = "\n".join(f"  {i}. {c}" for i, c in enumerate(self.calls, 1))
        pytest.fail(
            f"{nodeid} made {len(self.calls)} unexpected call(s) to "
            f"OpenRouterClient._post (the live LLM provider). The call was "
            f"blocked, but the test must script every LLM interaction it "
            f"triggers (e.g. the `approving_reviewer` fixture for the worker's "
            f"self-review step).\nUnexpected calls:\n{listing}",
            pytrace=False,
        )


def real_post_allowed(item: pytest.Item) -> bool:
    """True only for a marked test inside an allow-listed module. A
    marker used anywhere else is a hard failure, not a silent opt-out."""
    if item.get_closest_marker(REAL_POST_MARKER) is None:
        return False
    relative_path = item.nodeid.split("::", 1)[0]
    if relative_path not in REAL_POST_ALLOWED_MODULES:
        pytest.fail(
            f"@pytest.mark.{REAL_POST_MARKER} is not permitted in "
            f"{relative_path}; allowed only in: "
            f"{sorted(REAL_POST_ALLOWED_MODULES)}",
            pytrace=False,
        )
    return True
