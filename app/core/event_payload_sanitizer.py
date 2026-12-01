"""Sanitizes execution-event payloads before they are persisted or exposed.

Execution events are a durable, user-visible progress log (REST history
and the SSE stream). Their payloads are assembled from data this
platform does not control -- model-generated tool arguments, tool
output, provider error strings, specialist-agent text -- so every
payload passes through ``sanitize_event_payload`` on the way INTO the
database (ExecutionEventRepository) and again on the way OUT (history
API, SSE), which also covers rows written before this module existed.

What it guarantees for the returned payload:

* Values under credential-like keys (password, token, api_key,
  authorization, cookie, ...) are replaced with ``[REDACTED]``.
* Values under prompt-like keys (system_prompt, messages, history, ...)
  are replaced with ``[REDACTED]``: internal prompts and raw model
  context are never part of a progress event.
* Credential-shaped substrings inside any string (bearer tokens, JWTs,
  provider API keys, private-key blocks, ``user:pass@`` URL userinfo,
  ``password=...`` assignments) are replaced, as are the literal values
  of this deployment's own configured secrets.
* The result is plain JSON data of bounded size: bounded string length,
  nesting depth, container width and total node count.

It is idempotent: sanitizing an already sanitized payload returns an
equal payload.

``message_update`` is the one deliberate exception to substring
scrubbing and truncation. Its payload is a snapshot of the assistant
message itself -- the same content the owner reads from the messages
API -- and the chat UI renders the reply from it, so altering or
truncating it would corrupt the reply rather than protect anything. It
is reduced to its known fields, and configured platform secrets are
still removed from it.

``reply_delta`` (a fragment of that same reply while it streams) follows
the same policy for the same reason: substring scrubbing or truncating a
fragment would corrupt the reply being assembled. The worker removes
configured secrets from the cumulative reply text before it cuts
fragments, holding back any tail that could still become one
(app/workers/execution_progress.py, ReplyStreamRecorder), so a secret
split across two fragments is never written; this module removes
literals once more per fragment.
"""
import re
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from app.core.config import get_settings

REDACTED = "[REDACTED]"
TRUNCATED = "[TRUNCATED]"
_TRUNCATION_SUFFIX = "...[truncated]"

MAX_STRING_CHARS = 4000
MAX_KEY_CHARS = 128
MAX_DEPTH = 6
MAX_CONTAINER_ITEMS = 50
MAX_TOTAL_NODES = 500

_REPLY_DELTA_EVENT = "reply_delta"
_REPLY_DELTA_FIELDS = ("execution_id", "segment", "offset", "text")

# A configured secret shorter than this is not scrubbed as a literal: a
# trivially short value would match unrelated text everywhere.
_MIN_SECRET_LITERAL_CHARS = 8

_MESSAGE_UPDATE_EVENT = "message_update"
_MESSAGE_UPDATE_FIELDS = (
    "id",
    "conversation_id",
    "role",
    "content",
    "status",
    "selected_agent_id",
    "selected_model",
    "created_at",
    "error",
)

# Matched against whole "words" of a normalized key (snake_case parts),
# so `input_tokens` / `max_tokens` (usage counters) are NOT credentials
# while `token`, `access_token` and `refreshToken` are.
_SENSITIVE_KEY_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "secrets",
        "token",
        "apikey",
        "authorization",
        "auth",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "bearer",
        "jwt",
        "signature",
        "privatekey",
        "sessionid",
        "dsn",
    }
)
_SENSITIVE_KEY_PHRASES = (
    "api_key",
    "access_key",
    "private_key",
    "secret_key",
    "signing_key",
    "encryption_key",
    "session_id",
    "database_url",
    "redis_url",
    "broker_url",
    "connection_string",
)
_PROMPT_KEYS = frozenset(
    {
        "system_prompt",
        "internal_prompt",
        "developer_prompt",
        "prompt",
        "prompts",
        "system_message",
        "instructions",
        "messages",
        "history",
        "chat_history",
    }
)

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

_SECRET_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
        REDACTED,
    ),
    # JSON Web Tokens (three base64url segments, header starts with {" ).
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
        REDACTED,
    ),
    (
        re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
        rf"\1 {REDACTED}",
    ),
    # Provider / platform key formats.
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), REDACTED),
    # scheme://user:password@host
    (
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"),
        rf"\1{REDACTED}@",
    ),
    # password=..., api_key: "...", {"token": "..."}
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|passphrase|secret|token|api[_-]?key|access[_-]?key"
            r"|secret[_-]?key|client[_-]?secret|authorization)\b"
            # An optional closing quote covers JSON text: "api_key": "..."
            r"([\"']?\s*[:=]\s*)"
            r"(\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)"
        ),
        rf"\1\2{REDACTED}",
    ),
)


def _normalize_key(key: str) -> str:
    return _NON_ALNUM.sub("_", _CAMEL_BOUNDARY.sub("_", key).lower()).strip("_")


def _is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if not normalized:
        return False
    if normalized in _PROMPT_KEYS:
        return True
    if any(word in _SENSITIVE_KEY_WORDS for word in normalized.split("_")):
        return True
    return any(phrase in normalized for phrase in _SENSITIVE_KEY_PHRASES)


def _url_password(url: str) -> str | None:
    try:
        password = urlsplit(url).password
    except ValueError:
        return None
    return password or None


@lru_cache(maxsize=8)
def _secret_literals(*raw_values: str) -> tuple[str, ...]:
    """Literal secret strings to scrub, longest first so a secret that
    contains another is replaced whole."""
    literals: set[str] = set()
    for value in raw_values:
        if not value:
            continue
        if "://" in value:
            password = _url_password(value)
            if password:
                literals.add(password)
                literals.add(unquote(password))
        else:
            literals.add(value)
    return tuple(
        sorted(
            (lit for lit in literals if len(lit) >= _MIN_SECRET_LITERAL_CHARS),
            key=len,
            reverse=True,
        )
    )


def _configured_secret_literals() -> tuple[str, ...]:
    settings = get_settings()
    return _secret_literals(
        *settings.secret_key_ring(),
        settings.openrouter_api_key,
        settings.groq_api_key,
        settings.database_url,
        settings.redis_url,
        settings.celery_broker_url,
    )


def _scrub_configured_secrets(value: str, literals: tuple[str, ...]) -> str:
    for literal in literals:
        if literal in value:
            value = value.replace(literal, REDACTED)
    return value


def _scrub_string(value: str, literals: tuple[str, ...]) -> str:
    value = _scrub_configured_secrets(value, literals)
    for pattern, replacement in _SECRET_VALUE_PATTERNS:
        value = pattern.sub(replacement, value)
    if len(value) > MAX_STRING_CHARS:
        value = value[: MAX_STRING_CHARS - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
    return value


class _Budget:
    """Caps the total number of values kept from one payload."""

    def __init__(self, nodes: int):
        self.remaining = nodes

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


def _sanitize_value(value: Any, depth: int, budget: _Budget, literals: tuple[str, ...]) -> Any:
    if not budget.take():
        return TRUNCATED
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        # NaN / infinity are not valid JSON.
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, str):
        return _scrub_string(value, literals)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[BINARY]"
    if isinstance(value, Mapping):
        if depth >= MAX_DEPTH:
            return TRUNCATED
        return _sanitize_mapping(value, depth + 1, budget, literals)
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth >= MAX_DEPTH:
            return TRUNCATED
        items = list(value)
        sanitized = [
            _sanitize_value(item, depth + 1, budget, literals)
            for item in items[:MAX_CONTAINER_ITEMS]
        ]
        if len(items) > MAX_CONTAINER_ITEMS and sanitized[-1] != TRUNCATED:
            sanitized.append(TRUNCATED)
        return sanitized
    # Unknown object: never rely on an arbitrary __repr__ being safe.
    return _scrub_string(str(value), literals)


def _sanitize_mapping(
    value: Mapping, depth: int, budget: _Budget, literals: tuple[str, ...]
) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for index, (raw_key, item) in enumerate(value.items()):
        if index >= MAX_CONTAINER_ITEMS:
            sanitized[TRUNCATED] = True
            break
        key = _scrub_string(str(raw_key), literals)[:MAX_KEY_CHARS]
        if _is_sensitive_key(str(raw_key)):
            # Keep the key (it is useful to see THAT a credential was
            # supplied), never the value. None stays None: nothing to hide.
            sanitized[key] = None if item is None else REDACTED
            continue
        sanitized[key] = _sanitize_value(item, depth, budget, literals)
    return sanitized


def _sanitize_message_update(payload: Mapping, literals: tuple[str, ...]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for field in _MESSAGE_UPDATE_FIELDS:
        if field not in payload:
            continue
        value = payload[field]
        if isinstance(value, str):
            value = _scrub_configured_secrets(value, literals)
        elif isinstance(value, (datetime, date)):
            value = value.isoformat()
        elif value is not None and not isinstance(value, (bool, int)):
            value = _scrub_configured_secrets(str(value), literals)
        sanitized[field] = value
    return sanitized


def _sanitize_reply_delta(payload: Mapping, literals: tuple[str, ...]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for field in _REPLY_DELTA_FIELDS:
        value = payload.get(field)
        if field == "text":
            sanitized[field] = _scrub_configured_secrets(value, literals) if isinstance(
                value, str
            ) else ""
        elif field == "segment":
            sanitized[field] = str(value)[:64] if value is not None else ""
        else:
            sanitized[field] = value if isinstance(value, int) and not isinstance(
                value, bool
            ) else 0
    return sanitized


def scrub_configured_secrets(value: str) -> str:
    """Removes the literal values of this deployment's configured secrets
    from ``value`` (no pattern scrubbing, no truncation)."""
    return _scrub_configured_secrets(value, _configured_secret_literals())


def configured_secret_literals() -> tuple[str, ...]:
    return _configured_secret_literals()


def sanitize_text(value: str | None) -> str | None:
    """Scrubs credential-shaped substrings and configured secrets from a
    single free-text value (for example an error string) and bounds its
    length. None stays None."""
    if value is None:
        return None
    return _scrub_string(str(value), _configured_secret_literals())


def sanitize_event_payload(event_type: str, payload: Any) -> dict[str, Any]:
    """Returns a safe, bounded, JSON-serializable copy of ``payload``.

    ``payload`` is never mutated. A payload that is not a mapping is not
    a valid event payload and yields an empty dict.
    """
    if not isinstance(payload, Mapping):
        return {}
    literals = _configured_secret_literals()
    if event_type == _MESSAGE_UPDATE_EVENT:
        return _sanitize_message_update(payload, literals)
    if event_type == _REPLY_DELTA_EVENT:
        return _sanitize_reply_delta(payload, literals)
    return _sanitize_mapping(payload, 1, _Budget(MAX_TOTAL_NODES), literals)
