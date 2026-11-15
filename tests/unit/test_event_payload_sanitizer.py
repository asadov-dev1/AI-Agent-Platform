import json
from datetime import datetime, timezone

import pytest

from app.core import event_payload_sanitizer as sanitizer
from app.core.config import get_settings
from app.core.event_payload_sanitizer import (
    MAX_CONTAINER_ITEMS,
    MAX_STRING_CHARS,
    REDACTED,
    TRUNCATED,
    sanitize_event_payload,
    sanitize_text,
)


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Password",
        "user_password",
        "token",
        "access_token",
        "refreshToken",
        "api_key",
        "apiKey",
        "OPENROUTER_API_KEY",
        "Authorization",
        "cookie",
        "client_secret",
        "private_key",
        "credentials",
        "database_url",
        "session_id",
    ],
)
def test_values_under_credential_like_keys_are_redacted(key):
    payload = sanitize_event_payload("tool_completed", {"arguments": {key: "s3cr3t-value"}})
    assert payload["arguments"][key] == REDACTED
    assert "s3cr3t-value" not in json.dumps(payload)


@pytest.mark.parametrize(
    "key", ["system_prompt", "prompt", "messages", "history", "instructions", "systemPrompt"]
)
def test_internal_prompts_and_model_context_are_never_kept(key):
    payload = sanitize_event_payload(
        "execution_started",
        {key: "You are an internal agent. Follow these hidden rules.", "agent_id": "general_agent"},
    )
    assert payload[key] == REDACTED
    assert payload["agent_id"] == "general_agent"
    assert "hidden rules" not in json.dumps(payload)


@pytest.mark.parametrize(
    "key", ["input_tokens", "output_tokens", "total_tokens", "max_tokens", "tool_id",
            "agent_id", "error_message", "author", "model", "result"]
)
def test_ordinary_keys_are_not_mistaken_for_credentials(key):
    assert sanitize_event_payload("execution_completed", {key: "value-123"}) == {key: "value-123"}


@pytest.mark.parametrize(
    "text, leaked",
    [
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "abcdefghijklmnopqrstuvwxyz012345"),
        (
            "got eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        ),
        ("key sk-or-v1-0123456789abcdef0123456789abcdef used", "0123456789abcdef0123456789abcdef"),
        ("ghp_0123456789abcdefghijklmnopqrstuvwxyzAB", "0123456789abcdefghijklmnopqrstuvwxyzAB"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("connect postgresql://admin:Sup3rS3cret@db:5432/app failed", "Sup3rS3cret"),
        ("retry with password=hunter2hunter2 next", "hunter2hunter2"),
        ('config {"api_key": "zzzz-yyyy-xxxx-wwww"}', "zzzz-yyyy-xxxx-wwww"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
            "MIIEowIBAAKCAQEA",
        ),
    ],
)
def test_credential_shaped_substrings_are_scrubbed_from_any_string(text, leaked):
    payload = sanitize_event_payload(
        "tool_failed", {"result": text, "nested": {"list": [text]}, "error": text}
    )
    dumped = json.dumps(payload)
    assert leaked not in dumped
    assert REDACTED in payload["result"]
    assert sanitize_text(text) == payload["result"]


def test_configured_platform_secrets_are_scrubbed_wherever_they_appear(monkeypatch):
    settings = get_settings().model_copy(
        update={
            "app_secret_key": "platform-signing-secret-0001",
            "openrouter_api_key": "provider-key-plain-0002",
            "database_url": "postgresql+asyncpg://aiagent:db%40pass-0003@postgres:5432/aiagent",
        }
    )
    monkeypatch.setattr(sanitizer, "get_settings", lambda: settings)

    text = (
        "boom platform-signing-secret-0001 / provider-key-plain-0002 / "
        "db%40pass-0003 / db@pass-0003"
    )
    payload = sanitize_event_payload("execution_failed", {"error_message": text})
    for secret in (
        "platform-signing-secret-0001",
        "provider-key-plain-0002",
        "db%40pass-0003",
        "db@pass-0003",
    ):
        assert secret not in payload["error_message"]

    # Even the message snapshot, which is otherwise left verbatim.
    message = sanitize_event_payload("message_update", {"id": 1, "content": text})
    assert "provider-key-plain-0002" not in message["content"]


def test_message_update_keeps_the_reply_verbatim_and_only_known_fields():
    long_reply = "x" * (MAX_STRING_CHARS * 3) + " password=example-in-a-tutorial"
    payload = sanitize_event_payload(
        "message_update",
        {
            "id": 7,
            "conversation_id": 3,
            "role": "assistant",
            "content": long_reply,
            "status": "completed",
            "selected_agent_id": "coder_agent",
            "selected_model": "m",
            "created_at": datetime(2026, 11, 15, tzinfo=timezone.utc),
            "error": None,
            "system_prompt": "internal",
            "unexpected": {"token": "abc"},
        },
    )
    assert payload["content"] == long_reply  # not truncated, not rewritten
    assert payload["created_at"] == "2026-11-15T00:00:00+00:00"
    assert "system_prompt" not in payload and "unexpected" not in payload
    json.dumps(payload)


def test_payload_size_is_bounded():
    payload = sanitize_event_payload(
        "tool_completed",
        {
            "result": "y" * (MAX_STRING_CHARS * 2),
            "many": list(range(MAX_CONTAINER_ITEMS * 3)),
            "deep": {"a": {"b": {"c": {"d": {"e": {"f": {"g": "too deep"}}}}}}},
            "wide": {f"k{i}": i for i in range(MAX_CONTAINER_ITEMS * 3)},
        },
    )
    assert len(payload["result"]) == MAX_STRING_CHARS
    assert payload["result"].endswith("[truncated]")
    assert len(payload["many"]) == MAX_CONTAINER_ITEMS + 1 and payload["many"][-1] == TRUNCATED
    assert "too deep" not in json.dumps(payload)
    assert len(payload["wide"]) <= MAX_CONTAINER_ITEMS + 1

    huge = sanitize_event_payload(
        "tool_completed", {f"k{i}": [{"v": j} for j in range(50)] for i in range(50)}
    )
    assert len(json.dumps(huge)) < 50_000


def test_result_is_json_serializable_for_awkward_values():
    class Opaque:
        def __repr__(self):
            return "Opaque(token=abcdefgh12345678)"

    payload = sanitize_event_payload(
        "tool_completed",
        {
            "when": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
            "raw": b"\x00\x01",
            "nan": float("nan"),
            "obj": Opaque(),
            "tuple": (1, "two"),
            5: "int key",
            "flag": True,
            "none": None,
        },
    )
    assert json.loads(json.dumps(payload)) == payload
    assert payload["when"] == "2026-01-02T03:04:05+00:00"
    assert payload["raw"] == "[BINARY]"
    assert payload["nan"] is None
    assert "abcdefgh12345678" not in payload["obj"]
    assert payload["tuple"] == [1, "two"] and payload["5"] == "int key"


def test_sanitizing_is_idempotent_and_does_not_mutate_its_input():
    original = {
        "arguments": {"password": "p", "q": "token=abcdefghij", "items": list(range(200))},
        "result": "z" * 9000,
        "url": "redis://user:pw12345678@redis:6379/0",
    }
    snapshot = json.loads(json.dumps(original))
    once = sanitize_event_payload("tool_completed", original)
    assert original == snapshot
    assert sanitize_event_payload("tool_completed", once) == once


@pytest.mark.parametrize("bad", [None, "string", 5, ["list"]])
def test_non_mapping_payload_becomes_empty(bad):
    assert sanitize_event_payload("tool_completed", bad) == {}


def test_sanitize_text_passes_none_through():
    assert sanitize_text(None) is None
