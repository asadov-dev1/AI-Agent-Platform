"""Browser security policy: URL validation, domain rules, action sensitivity.

Standard library only, on purpose: this module is shipped verbatim into the
browser container next to the driver (app/browser/driver.py), so the checks
the host applies before a run and the checks the container applies while it
runs are the same code. Every function fails closed -- anything it cannot
positively classify as safe is rejected or treated as sensitive.
"""
import ipaddress
import re
from urllib.parse import urlsplit

MAX_URL_CHARS = 2000
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".corp", ".intranet")
_BLOCKED_HOSTS = frozenset({"localhost", "metadata.google.internal"})


class BrowserPolicyError(ValueError):
    """A URL, domain or action the browser policy refuses."""


def normalize_domains(values) -> list[str]:
    out: list[str] = []
    for value in values or []:
        host = str(value).strip().lower().lstrip("*.").rstrip(".")
        if host and re.fullmatch(r"[a-z0-9.-]{1,253}", host) and host not in out:
            out.append(host)
    return out


def effective_allowed(global_list, session_list) -> list[str]:
    """The allowed-domain list a session runs under: its own list narrowed by
    the deployment's. Empty means "any public host". When the narrowing leaves
    nothing, the result matches no host at all (fail closed)."""
    global_list, session_list = normalize_domains(global_list), normalize_domains(session_list)
    if not global_list:
        return session_list
    chosen = [d for d in (session_list or global_list) if host_matches(d, global_list)]
    return chosen or ["no-allowed-domain.invalid"]


def host_matches(host: str, patterns) -> bool:
    host = host.lower().rstrip(".")
    return any(host == p or host.endswith("." + p) for p in patterns)


def is_public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_host(host: str, allowed=(), blocked=(), *, enforce_allowed: bool = True) -> None:
    host = (host or "").lower().rstrip(".")
    if not host:
        raise BrowserPolicyError("The URL has no host.")
    try:
        ipaddress.ip_address(host.strip("[]"))
        literal = True
    except ValueError:
        literal = False
    if literal:
        if not is_public_ip(host.strip("[]")):
            raise BrowserPolicyError("That address is not a public internet address.")
    elif host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
        raise BrowserPolicyError("That host name is not a public internet host.")
    if blocked and host_matches(host, blocked):
        raise BrowserPolicyError("That domain is blocked.")
    if enforce_allowed and allowed and not host_matches(host, allowed):
        raise BrowserPolicyError("That domain is not in the allowed domain list.")


def validate_url(url: str, allowed=(), blocked=(), *, allow_http: bool = False) -> str:
    """Returns the cleaned URL or raises BrowserPolicyError."""
    if not isinstance(url, str) or not url.strip() or len(url) > MAX_URL_CHARS:
        raise BrowserPolicyError("The URL is empty or too long.")
    url = url.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise BrowserPolicyError("The URL contains control characters.")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise BrowserPolicyError("The URL is not valid.") from exc
    schemes = ("https", "http") if allow_http else ("https",)
    if parts.scheme not in schemes:
        raise BrowserPolicyError("Only " + " or ".join(s + "://" for s in schemes) + " URLs are allowed.")
    if parts.username or parts.password:
        raise BrowserPolicyError("URLs containing credentials are not allowed.")
    if port not in (None, 80, 443):
        raise BrowserPolicyError("Only the default web ports are allowed.")
    check_host(parts.hostname or "", allowed, blocked)
    return url


# --- action sensitivity ------------------------------------------------------------------------
_CATEGORIES: tuple[tuple[str, re.Pattern], ...] = (
    ("purchase", re.compile(
        r"\b(buy|purchase|checkout|check out|place (your )?order|order now|pay|payment|subscribe|donate|"
        r"add to cart|upgrade|billing|transfer|withdraw)\b", re.I)),
    ("account_change", re.compile(
        r"\b(delete|remove|close|deactivate|cancel) (my |your |the )?(account|profile|subscription)\b|"
        r"\b(change|reset|update) (my |your )?(password|email|username|phone)\b|"
        r"\b(sign ?up|register|create (an )?account|unsubscribe|save changes|revoke|authorize|grant access)\b", re.I)),
    ("external_communication", re.compile(
        r"\b(send|post|publish|tweet|reply|comment|share|invite|submit|message|email|contact us|apply)\b", re.I)),
    ("confirmation", re.compile(r"\b(confirm|yes, ?(delete|remove|proceed)|i agree|accept and continue)\b", re.I)),
)
_CREDENTIAL_INPUT_TYPES = frozenset({"password"})
_CREDENTIAL_AUTOCOMPLETE = re.compile(r"(password|cc-|one-time-code|card)", re.I)
_CREDENTIAL_NAME = re.compile(r"(passw|passcode|\bpin\b|cvv|cvc|card.?number|ssn|secret|otp)", re.I)


def is_credential_field(el: dict) -> bool:
    return bool(
        (el.get("type") or "").lower() in _CREDENTIAL_INPUT_TYPES
        or _CREDENTIAL_AUTOCOMPLETE.search(el.get("autocomplete") or "")
        or _CREDENTIAL_NAME.search(el.get("name") or "")
    )


def classify_click(el: dict) -> str | None:
    """The sensitivity category of clicking ``el`` (a snapshot descriptor), or None.

    Non-GET form submissions are always sensitive; so is anything whose
    visible label, name or value reads like a purchase, account change or
    outgoing message. mailto:/tel: links are refused outright elsewhere.
    """
    method = (el.get("form_method") or "").lower()
    if el.get("is_submit") and el.get("in_form") and method != "get":
        return "submission"
    label = " ".join(str(el.get(k) or "") for k in ("text", "name", "value", "aria_label", "title"))[:400]
    for category, pattern in _CATEGORIES:
        if pattern.search(label):
            return category
    return None


def classify_enter(el: dict) -> str | None:
    """Pressing Enter / submitting from a text field submits its form."""
    if el.get("in_form") and (el.get("form_method") or "").lower() != "get":
        return "submission"
    return None


def blocked_link(href: str | None) -> bool:
    return bool(href) and href.strip().lower().split(":", 1)[0] in ("mailto", "tel", "sms", "javascript", "data", "file", "blob")
