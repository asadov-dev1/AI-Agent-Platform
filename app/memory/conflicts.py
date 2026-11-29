"""Deduplication and contradiction heuristics for memories.

Deterministic and conservative -- it flags candidates for the user to
review and never rewrites or deletes. Two memories about the same thing
are a *possible contradiction* when their wording overlaps strongly but
they disagree on polarity (one negates what the other asserts) or on a
number. Embeddings are used by the caller only to pick candidate pairs;
the decision here is purely lexical so it is explainable to the user.
"""
import re
from dataclasses import dataclass

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_NEGATIONS = frozenset(
    {
        "not", "no", "never", "none", "without", "dont", "doesnt", "isnt", "arent", "wont",
        "cannot", "cant", "dislike", "dislikes", "stopped", "quit", "former", "formerly",
        "nicht", "kein", "нет", "не", "никогда",
    }
)
_STOPWORDS = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "to", "of", "and", "or", "in", "on", "at",
        "for", "with", "that", "this", "it", "as", "by", "be", "user", "do", "does", "did",
        "doe", "has", "have", "will", "would", "can", "could",
    }
)
MIN_OVERLAP = 0.5


def _words(text: str) -> list[str]:
    return [w.replace("'", "") for w in _TOKEN.findall(text.lower().replace("'", ""))]


def _stem(word: str) -> str:
    """Crude plural/3rd-person normalisation: likes -> like."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def content_tokens(text: str) -> frozenset[str]:
    return frozenset(
        _stem(w)
        for w in _words(text)
        if w not in _NEGATIONS and w not in _STOPWORDS and len(w) > 1
    )


def jaccard(a: str, b: str) -> float:
    ta, tb = content_tokens(a), content_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _negated(text: str) -> bool:
    return any(w in _NEGATIONS for w in _words(text))


def _numbers(text: str) -> frozenset[str]:
    return frozenset(n.replace(",", ".") for n in _NUMBER.findall(text))


@dataclass(frozen=True)
class ConflictVerdict:
    reason: str
    kind: str = "negation"  # negation | value


def is_near_duplicate(a: str, b: str) -> bool:
    """Same content up to word order/filler: high overlap and same polarity/numbers."""
    return (
        jaccard(a, b) >= 0.9
        and _negated(a) == _negated(b)
        and _numbers(a) == _numbers(b)
    )


def find_contradiction(a: str, b: str) -> ConflictVerdict | None:
    """A reason when ``a`` and ``b`` look contradictory, else None."""
    if jaccard(a, b) < MIN_OVERLAP:
        return None
    if _negated(a) != _negated(b):
        return ConflictVerdict("One statement negates the other")
    numbers_a, numbers_b = _numbers(a), _numbers(b)
    if numbers_a and numbers_b and numbers_a != numbers_b:
        return ConflictVerdict(
            f"Different values for the same subject ({', '.join(sorted(numbers_a))} vs "
            f"{', '.join(sorted(numbers_b))})",
            kind="value",
        )
    return None
