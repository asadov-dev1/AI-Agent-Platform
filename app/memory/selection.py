"""Post-fusion selection of recalled memories.

Pure functions, no I/O. ``fuse`` (app/memory/scoring.py) ranks every
candidate; this module decides which of them are worth putting in front
of a model:

1. the long tail is cut -- a hit far below the best hit's score is noise
   the prompt does not need (``RELATIVE_FLOOR``);
2. redundancy is removed -- a near-duplicate of a better-ranked hit adds
   tokens, not information;
3. contradictions are resolved for the prompt -- when two selected
   memories contradict each other (an open conflict, or the deterministic
   check in app/memory/conflicts.py -- stricter for number-only
   differences -- when no verdict was recorded), only
   the more trustworthy one is passed on: user-stated beats inferred,
   then higher confidence, then the more recently updated. A conflict
   the user DISMISSED means "both are true" and keeps both.

Weak lexical noise is handled before this point: function words never
reach the full-text query (QUERY_STOPWORDS in memory_repository.py).

Nothing here changes stored data: a suppressed memory stays in the
database (and in the conflict queue) exactly as it was.
"""
from dataclasses import dataclass, field

from app.memory.conflicts import find_contradiction, jaccard
from app.memory.scoring import Scored

# Hits scoring below this fraction of the best hit are dropped.
RELATIVE_FLOOR = 0.3
# Content-word overlap at or above which two memories say the same thing.
REDUNDANT_JACCARD = 0.8
# Two statements that differ only in a number are treated as contradicting
# each other at recall time only when they otherwise say nearly the same
# thing: "the team has 5 engineers" / "... 8 engineers" contradict, but
# "order 1234 shipped" / "order 5678 shipped" are two true facts.
VALUE_CONFLICT_JACCARD = 0.75
_CERTAINTY_RANK = {"uncertain": 0, "inferred": 1, "stated": 2}


@dataclass
class Selection:
    hits: list[Scored]
    dropped: dict[str, int] = field(default_factory=dict)

    def _drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1


def trust_key(memory) -> tuple:
    """Higher is more trustworthy (used to pick a contradiction's winner)."""
    updated = memory.updated_at.timestamp() if memory.updated_at is not None else 0.0
    return (_CERTAINTY_RANK.get(memory.certainty, 0), float(memory.confidence), updated, memory.id)


def _contradicts(a, b) -> bool:
    verdict = find_contradiction(a.content, b.content)
    if verdict is None:
        return False
    return verdict.kind != "value" or jaccard(a.content, b.content) >= VALUE_CONFLICT_JACCARD


def _redundant(a, b) -> bool:
    if a.content_hash == b.content_hash:
        return True
    if jaccard(a.content, b.content) < REDUNDANT_JACCARD:
        return False
    # Same words but different polarity/numbers is a contradiction, not a copy.
    return find_contradiction(a.content, b.content) is None


def select(
    scored: list[Scored],
    limit: int,
    *,
    conflicts: dict[tuple[int, int], str] | None = None,
) -> Selection:
    """Picks at most ``limit`` hits from best-first ``scored``.

    ``conflicts`` maps an ordered pair of memory ids (smaller first) to
    the recorded conflict status (open | resolved | dismissed)."""
    conflicts = conflicts or {}
    result = Selection(hits=[])
    if not scored:
        return result
    floor = scored[0].score * RELATIVE_FLOOR
    for hit in scored:
        if len(result.hits) >= limit:
            break
        if hit.score < floor:
            result._drop("below_floor")
            continue
        memory = hit.memory
        if any(_redundant(memory, kept.memory) for kept in result.hits):
            result._drop("redundant")
            continue
        loser_index = None
        suppressed = False
        for index, kept in enumerate(result.hits):
            pair = (min(memory.id, kept.memory.id), max(memory.id, kept.memory.id))
            status = conflicts.get(pair)
            if status == "dismissed":
                continue
            if status != "open" and not _contradicts(memory, kept.memory):
                continue
            if trust_key(memory) > trust_key(kept.memory):
                loser_index = index
            else:
                suppressed = True
            break
        if suppressed:
            result._drop("contradicted")
            continue
        if loser_index is not None:
            result.hits.pop(loser_index)
            result._drop("contradicted")
        result.hits.append(hit)
    return result
