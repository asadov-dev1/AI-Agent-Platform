"""Sensitive-data filtering for text captured in a browser.

The extension filters before sending; this module is the authoritative
server-side pass, so a modified or outdated client can never push
credentials or payment data into a conversation, memory or research
question. It is deliberately conservative pattern matching, not a promise
of perfect detection: the user still sees and approves what is sent.
"""
import re
from dataclasses import dataclass, field

_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("api_key", re.compile(
        r"\b(?:aap_[0-9a-f]{8}_[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{16,}"
        r"|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}"
        r"|AIza[0-9A-Za-z_-]{35})\b"
    )),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("credential_assignment", re.compile(
        r"(?i)\b(pass(?:word|wd)?|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)\b"
        r"(\s*[:=]\s*)(?:\"[^\"\n]{1,200}\"|'[^'\n]{1,200}'|[^\s\"',;]{1,200})"
    )),
    ("us_ssn", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,4})?\b")),
)
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass
class RedactionResult:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def redact(text: str) -> RedactionResult:
    """Replaces sensitive spans with ``[redacted:<kind>]`` and counts them."""
    counts: dict[str, int] = {}

    def bump(kind: str) -> None:
        counts[kind] = counts.get(kind, 0) + 1

    out = text.replace("\x00", "")
    for kind, pattern in _PATTERNS:
        if kind == "credential_assignment":
            def repl(m: re.Match, kind=kind) -> str:
                bump(kind)
                return f"{m.group(1)}{m.group(2)}[redacted:{kind}]"
        else:
            def repl(m: re.Match, kind=kind) -> str:
                bump(kind)
                return f"[redacted:{kind}]"
        out = pattern.sub(repl, out)

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            bump("payment_card")
            return "[redacted:payment_card]"
        return m.group(0)

    out = _CARD.sub(card, out)
    return RedactionResult(out, counts)
