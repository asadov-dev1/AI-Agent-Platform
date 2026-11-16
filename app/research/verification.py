"""Evidence-based claim verification -- deterministic, no model opinions.

The analyst model proposes claims, each citing library sources with a
verbatim quote. This module decides what survives:

* a citation counts only if the source exists in THIS research's library
  and the quote appears (normalised) in the text the platform stored for
  that source -- a fabricated source id or quote is dropped;
* "independent" means a different registrable domain and different page
  content (syndicated copies do not corroborate each other);
* status follows from the surviving evidence alone:

  unsupported   no surviving citation
  contradicted  at least one surviving contradicting citation
  outdated      time-sensitive and its newest dated support is older than
                the configured age
  single_source supported by one independent domain
  verified      supported by two or more independent domains

The critic's challenges (app/services/research_pipeline) annotate claims
but never change a status: a verdict nobody can audit must not overrule
the evidence.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.research.urls import registrable_domain

MIN_QUOTE_CHARS = 20
MAX_QUOTE_CHARS = 500
MAX_CLAIM_CHARS = 600
_SOURCE_REF_RE = re.compile(r"^\s*[Ss]?(\d{1,9})\s*$")
_ELLIPSIS_RE = re.compile(r"\.\.\.|…")
_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "\xa0": " "})


@dataclass
class SourceView:
    id: int
    domain: str
    title: str
    published_at: datetime | None
    text: str  # title + snippet + stored page text
    content_hash: str | None = None


@dataclass
class Citation:
    source_id: int
    quote: str


@dataclass
class RawClaim:
    text: str
    kind: str  # fact | estimate
    time_sensitive: bool
    section: str
    supporting: list[Citation]
    contradicting: list[Citation]


@dataclass
class VerifiedClaim:
    text: str
    kind: str
    time_sensitive: bool
    section: str
    status: str
    supporting: list[Citation]
    contradicting: list[Citation]
    independent_domains: int
    note: str
    dropped: int = 0  # citations discarded (unknown source / quote not found)
    index: int = 0  # position in the analyst's list (key findings refer to it)


@dataclass
class Analysis:
    claims: list[RawClaim]
    key_findings: list[int]
    open_questions: list[dict] = field(default_factory=list)


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.translate(_QUOTES)).strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    """True when every fragment of the quote (split at ellipses) occurs in
    the text. Fragments under 12 characters are ignored; a quote with no
    usable fragment or under MIN_QUOTE_CHARS in total never matches."""
    if not isinstance(quote, str) or len(quote.strip()) < MIN_QUOTE_CHARS:
        return False
    haystack = normalize(text)
    fragments = [normalize(part) for part in _ELLIPSIS_RE.split(quote)]
    fragments = [part for part in fragments if len(part) >= 12]
    return bool(fragments) and all(part in haystack for part in fragments)


def _citations(raw: object) -> list[Citation]:
    out: list[Citation] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        ref = item.get("source")
        match = _SOURCE_REF_RE.match(str(ref)) if ref is not None else None
        quote = item.get("quote")
        if match and isinstance(quote, str):
            out.append(Citation(int(match.group(1)), quote.strip()[:MAX_QUOTE_CHARS]))
    return out


def parse_analysis(raw: object, max_claims: int) -> Analysis:
    """Parses the analyst's JSON. Malformed structure raises ValueError;
    malformed individual claims are dropped."""
    if not isinstance(raw, str) or len(raw) > 120_000:
        raise ValueError("analysis is missing or too large")
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("analysis is not valid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        raise ValueError('analysis must be an object with a "claims" list')
    claims: list[RawClaim] = []
    for item in data["claims"][:max_claims]:
        if not isinstance(item, dict):
            continue
        claim_text = item.get("text")
        kind = item.get("kind")
        if not isinstance(claim_text, str) or not 10 <= len(claim_text.strip()) <= MAX_CLAIM_CHARS:
            continue
        if kind not in ("fact", "estimate"):
            continue
        section = item.get("section")
        claims.append(
            RawClaim(
                text=claim_text.strip(),
                kind=kind,
                time_sensitive=item.get("time_sensitive") is True,
                section=(section.strip()[:120] if isinstance(section, str) and section.strip() else "General"),
                supporting=_citations(item.get("supporting")),
                contradicting=_citations(item.get("contradicting")),
            )
        )
    if not claims:
        raise ValueError("analysis contains no usable claims")
    key = [
        i
        for i in (data.get("key_findings") if isinstance(data.get("key_findings"), list) else [])
        if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(claims)
    ]
    questions = []
    for item in data.get("open_questions", []) if isinstance(data.get("open_questions"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("question"), str) and item["question"].strip():
            why = item.get("why")
            questions.append(
                {"question": item["question"].strip()[:300], "why": why.strip()[:300] if isinstance(why, str) else ""}
            )
    return Analysis(claims=claims, key_findings=list(dict.fromkeys(key)), open_questions=questions[:15])


def _surviving(citations: list[Citation], sources: dict[int, SourceView]) -> tuple[list[Citation], int]:
    kept: list[Citation] = []
    seen: set[tuple[int, str]] = set()
    dropped = 0
    for citation in citations:
        source = sources.get(citation.source_id)
        key = (citation.source_id, normalize(citation.quote))
        if source is None or not quote_in_text(citation.quote, source.text):
            dropped += 1
        elif key not in seen:
            seen.add(key)
            kept.append(citation)
    return kept, dropped


def independent_sources(citations: list[Citation], sources: dict[int, SourceView]) -> list[SourceView]:
    """One representative source per registrable domain, ignoring pages
    whose content duplicates an already counted one."""
    domains: set[str] = set()
    hashes: set[str] = set()
    out: list[SourceView] = []
    for citation in citations:
        source = sources[citation.source_id]
        domain = registrable_domain(source.domain)
        if domain in domains or (source.content_hash and source.content_hash in hashes):
            continue
        domains.add(domain)
        if source.content_hash:
            hashes.add(source.content_hash)
        out.append(source)
    return out


def verify_claim(
    claim: RawClaim, sources: dict[int, SourceView], *, outdated_after_days: int, now: datetime | None = None
) -> VerifiedClaim:
    now = now or datetime.now(timezone.utc)
    supporting, dropped_s = _surviving(claim.supporting, sources)
    contradicting, dropped_c = _surviving(claim.contradicting, sources)
    independent = independent_sources(supporting, sources)
    notes: list[str] = []
    dropped = dropped_s + dropped_c
    if dropped:
        notes.append(f"{dropped} citation(s) discarded: unknown source or quote not found in the retrieved text")

    if not supporting and not contradicting:
        status = "unsupported"
        notes.append("No retrievable evidence supports this claim")
    elif contradicting:
        status = "contradicted"
        others = len(independent_sources(contradicting, sources))
        notes.append(f"Contradicted by {others} independent source(s)")
        if supporting:
            notes.append(f"supported by {len(independent)} independent source(s)")
    else:
        dated = [s.published_at for s in independent if s.published_at is not None]
        newest = max(dated) if dated else None
        if claim.time_sensitive and newest is not None and newest < now - timedelta(days=outdated_after_days):
            status = "outdated"
            notes.append(f"Newest supporting source is dated {newest.date().isoformat()}")
        elif len(independent) >= 2:
            status = "verified"
        else:
            status = "single_source"
            notes.append("Only one independent source")
        if claim.time_sensitive and newest is None and status != "outdated":
            notes.append("Time-sensitive claim, but no supporting source states a publication date")
    return VerifiedClaim(
        text=claim.text,
        kind=claim.kind,
        time_sensitive=claim.time_sensitive,
        section=claim.section,
        status=status,
        supporting=supporting,
        contradicting=contradicting,
        independent_domains=len(independent),
        note="; ".join(notes),
        dropped=dropped,
    )


def verify_all(
    analysis: Analysis, sources: dict[int, SourceView], *, outdated_after_days: int, now: datetime | None = None
) -> list[VerifiedClaim]:
    verified = []
    for index, claim in enumerate(analysis.claims):
        result = verify_claim(claim, sources, outdated_after_days=outdated_after_days, now=now)
        result.index = index
        verified.append(result)
    return verified
