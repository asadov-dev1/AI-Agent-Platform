"""Page-origin validation and per-domain rules for extension captures."""
import ipaddress
from urllib.parse import urlsplit

from app.core.exceptions import ValidationAppError

ALLOWED_SCHEMES = ("http", "https")
RULES = ("allow", "block")
MAX_RULES = 200


def normalize_domain(value: str) -> str:
    host = value.strip().lower().rstrip(".")
    if not host or len(host) > 253 or any(c in host for c in "/:@ ?#*"):
        raise ValidationAppError("Enter a bare domain such as example.com")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host and host != "localhost":
            raise ValidationAppError("Enter a bare domain such as example.com") from None
    return host


def host_of(url: str) -> str:
    """The lowercase hostname of an http(s) page URL; anything else (file:,
    chrome:, about:, data:, javascript:, ...) is rejected: the extension may
    only forward pages the user is browsing over the web."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        raise ValidationAppError("Invalid page URL") from None
    if parts.scheme not in ALLOWED_SCHEMES or not host:
        raise ValidationAppError("Only http(s) pages can be sent")
    return host


def matching_rule(host: str, rules: dict[str, str]) -> str | None:
    """The rule of the most specific domain covering ``host`` (a rule for
    example.com covers www.example.com). ``block`` wins a tie at one level."""
    labels = host.split(".")
    for i in range(len(labels)):
        rule = rules.get(".".join(labels[i:]))
        if rule is not None:
            return rule
    return None


def clean_url_for_storage(url: str) -> str:
    """Drops credentials, query string and fragment: they routinely carry
    tokens, session ids and personal data, and are not needed as context."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}{parts.path}"[:500]
