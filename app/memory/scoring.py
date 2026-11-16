"""Relevance, freshness and confidence scoring for memory retrieval.

Pure functions, no I/O. A candidate collects evidence from up to three
retrievers (semantic, lexical, graph); ``fuse`` combines them with
reciprocal-rank fusion (robust to the retrievers' incomparable score
scales) and then adjusts by freshness, confidence and certainty so that
an old, low-confidence or unverified memory never outranks a comparable
fresh, confirmed one.
"""
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

RRF_K = 60.0
# Weight of each retriever in the fused score.
RETRIEVER_WEIGHTS = {"semantic": 1.0, "text": 0.8, "graph": 0.6}
# Half-life, in days, of a memory's freshness by tier. Semantic knowledge
# decays slowest; short-term context fastest.
HALF_LIFE_DAYS = {"short_term": 3.0, "episodic": 45.0, "long_term": 180.0, "semantic": 365.0}
CERTAINTY_FACTOR = {"stated": 1.0, "inferred": 0.85, "uncertain": 0.6}
# Preferences and decisions stay relevant regardless of age.
TIMELESS_KINDS = frozenset({"preference", "decision"})


@dataclass
class Candidate:
    memory: object
    ranks: dict[str, int] = field(default_factory=dict)  # retriever -> 0-based rank
    distance: float | None = None  # best cosine distance, when semantic matched
    text_rank: float | None = None
    graph_hops: int | None = None


@dataclass(frozen=True)
class Scored:
    memory: object
    score: float
    match: str  # strongest retriever: semantic | text | graph
    relevance: float
    freshness: float
    confidence: float
    distance: float | None
    text_rank: float | None
    graph_hops: int | None
    matched_by: tuple[str, ...]


def freshness(
    tier: str, kind: str, updated_at: datetime | None, now: datetime | None = None
) -> float:
    """1.0 for new, halving every tier half-life; floored at 0.25 so old
    but still-valid knowledge remains findable."""
    if kind in TIMELESS_KINDS or updated_at is None:
        return 1.0
    now = now or datetime.now(timezone.utc)
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    age_days = max((now - updated_at).total_seconds() / 86400.0, 0.0)
    half_life = HALF_LIFE_DAYS.get(tier, HALF_LIFE_DAYS["long_term"])
    return max(0.25, math.pow(0.5, age_days / half_life))


def fuse(candidates: list[Candidate], *, now: datetime | None = None) -> list[Scored]:
    """Ranks candidates best-first."""
    scored: list[Scored] = []
    for cand in candidates:
        if not cand.ranks:
            continue
        relevance = sum(
            RETRIEVER_WEIGHTS[name] / (RRF_K + rank) for name, rank in cand.ranks.items()
        )
        # Normalise so a rank-0 hit in every retriever is 1.0.
        ceiling = sum(w / RRF_K for w in RETRIEVER_WEIGHTS.values())
        relevance = min(relevance / ceiling, 1.0)
        memory = cand.memory
        fresh = freshness(memory.tier, memory.kind, memory.updated_at, now)
        confidence = max(0.0, min(1.0, float(memory.confidence)))
        quality = (0.7 + 0.3 * fresh) * (0.5 + 0.5 * confidence) * CERTAINTY_FACTOR.get(
            memory.certainty, 0.6
        )
        strongest = min(cand.ranks, key=lambda name: (cand.ranks[name], -RETRIEVER_WEIGHTS[name]))
        scored.append(
            Scored(
                memory=memory,
                score=relevance * quality,
                match=strongest,
                relevance=relevance,
                freshness=fresh,
                confidence=confidence,
                distance=cand.distance,
                text_rank=cand.text_rank,
                graph_hops=cand.graph_hops,
                matched_by=tuple(sorted(cand.ranks)),
            )
        )
    scored.sort(key=lambda s: (-s.score, -s.memory.id))
    return scored
