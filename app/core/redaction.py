"""Secret/PII scrubbing for logs, metrics labels and ops payloads.

One implementation used by the JSON log formatter and the operations
alerting layer, so a credential that slips into an exception message or an
``extra`` field is masked before it reaches any sink.
"""
import re
from typing import Any

REDACTED = "[REDACTED]"

# Field names whose VALUE is never emitted, whatever it contains.
_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|authorization|api[_-]?key|cookie|credential|"
    r"private[_-]?key|signature|otp|mfa_code)",
    re.IGNORECASE,
)

# Value shapes that identify a credential inside free text.
_PATTERNS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"), REDACTED),  # JWT
    (re.compile(r"\b(sk|rk|pk|whsec)_[A-Za-z0-9_]{12,}"), REDACTED),  # Stripe-style
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),  # OpenRouter/OpenAI-style
    (re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),  # AWS key id
    (re.compile(r"(?i)\b(postgres(?:ql)?(?:\+\w+)?|redis|amqp|mysql)://[^\s/@:]*:[^\s/@]+@"), r"\1://" + REDACTED + "@"),
    (
        re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)(\s*[=:]\s*)[^\s,;&\"']+"),
        r"\1\2" + REDACTED,
    ),
)


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# ``token_family_id``, ``api_key_id``, ``secret_count`` identify or count a
# thing; they are not the secret itself, and masking them would blind the
# security-event logs that rely on them.
_NOT_A_SECRET = re.compile(r"(_ids?|_count|_type|_at|_seconds|_name|_prefix)$", re.IGNORECASE)


def is_sensitive_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY.search(key)) and not _NOT_A_SECRET.search(key)


def redact_value(value: Any, *, key: str | None = None, _depth: int = 0) -> Any:
    """Recursively masks sensitive keys and credential-shaped strings."""
    if key is not None and is_sensitive_key(key):
        return REDACTED
    if _depth > 6:
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact_value(v, key=str(k), _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_value(v, _depth=_depth + 1) for v in value]
    return value
