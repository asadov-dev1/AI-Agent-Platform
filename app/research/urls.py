"""URL canonicalisation and source-independence helpers.

Deduplication key of the source library: two URLs that differ only by
scheme, ``www.``, default port, fragment, tracking parameters, query
order or a trailing slash are the same source.
"""
import hashlib
import ipaddress
from urllib.parse import parse_qsl, urlencode, urlsplit

_TRACKING_PARAMS = frozenset(
    {"fbclid", "gclid", "dclid", "msclkid", "igshid", "mc_cid", "mc_eid", "ref", "ref_src", "source", "cmpid", "ocid"}
)
# Second-level labels that form part of the registrable suffix under a
# two-letter country code (bbc.co.uk, example.com.au, ...). A deliberately
# small heuristic -- no public-suffix list is bundled.
_SLD = frozenset({"co", "com", "org", "net", "gov", "ac", "edu", "or", "ne", "go"})


def canonicalize_url(url: str) -> str | None:
    """Canonical form of an http(s) URL, or None when it is not one."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    netloc = f"[{host}]" if ":" in host else host
    if port not in (None, 80, 443):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in _TRACKING_PARAMS)
    )
    canonical = f"https://{netloc}{path}"
    if query:
        canonical += "?" + urlencode(query)
    return canonical[:2000]


def clean_url(url: str) -> str:
    """The URL as shown to the user: tracking parameters and the fragment
    removed, scheme and host kept (unlike the canonical dedup key)."""
    try:
        parts = urlsplit(url.strip())
        query = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not (k.lower().startswith("utm_") or k.lower() in _TRACKING_PARAMS)
        ]
    except ValueError:
        return url.strip()[:2000]
    cleaned = parts._replace(query=urlencode(query), fragment="")
    return cleaned.geturl()[:2000]


def url_hash(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def registrable_domain(host: str) -> str:
    """Approximate registrable domain (``news.bbc.co.uk`` -> ``bbc.co.uk``).
    Sources sharing one are not independent of each other."""
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels[-1]) == 2 and labels[-2] in _SLD:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])
