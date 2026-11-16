"""Context engineering for autonomous steps: selection, compression and
token-budget management.

A step's prompt is built from the goal, the step's own instruction,
recalled memory and the outputs of the steps it depends on. Upstream
outputs and memory can be arbitrarily large, so instead of passing them
through (or truncating blindly) the assembler fits them into a token
budget:

* The step's own instruction and the goal are never compressed -- they are
  what the agent must do.
* Lower-priority material is compressed first (memory, then upstream
  outputs, largest first), each down to a floor, until the whole fits.
* Compression is extractive and deterministic (no extra model call, no
  extra cost, no new failure mode): passages are ranked by relevance to the
  step's instruction (term overlap) with a bias toward the beginning and
  end of the text, the best are kept in their original order and the gaps
  are marked, so the agent knows content was omitted.

Token counts use the same provider-agnostic character estimate as chat
history management (app/agents/context_manager.py).
"""
import re
from dataclasses import dataclass, field

from app.agents.context_manager import estimate_tokens

_WORD_RE = re.compile(r"[a-z0-9_]{3,}")
_STOPWORDS = frozenset(
    "the and for with that this from are was were has have had not but you your will can all any "
    "one out use using into over per its our their they them then than also been".split()
)
_OMITTED = "[… {n} passage(s) omitted for length …]"
_MIN_SECTION_TOKENS = 200


def _terms(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOPWORDS}


def _passages(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(parts) > 1:
        return parts
    return [p.strip() for p in text.splitlines() if p.strip()] or [text.strip()]


def compress_text(text: str, max_tokens: int, query: str, chars_per_token: int = 4) -> str:
    """Fits ``text`` into ``max_tokens`` keeping the passages most relevant
    to ``query``. Returns ``text`` unchanged when it already fits."""
    if estimate_tokens(text, chars_per_token) <= max_tokens:
        return text
    budget_chars = max(max_tokens * chars_per_token, 80)
    passages = _passages(text)
    query_terms = _terms(query)
    last = len(passages) - 1

    def score(index: int, passage: str) -> float:
        overlap = len(query_terms & _terms(passage)) / (len(query_terms) or 1)
        edge = 0.35 if index == 0 else 0.2 if index == last else 0.0
        return overlap + edge

    ranked = sorted(range(len(passages)), key=lambda i: (-score(i, passages[i]), i))
    kept: set[int] = set()
    used = len(_OMITTED.format(n=len(passages))) + 2
    for index in ranked:
        cost = len(passages[index]) + 2
        if used + cost > budget_chars:
            # A passage that alone exceeds the budget is cut, not dropped,
            # when nothing has been kept yet (e.g. one giant paragraph).
            if not kept:
                passages[index] = passages[index][: max(budget_chars - used - 40, 40)] + " […]"
                kept.add(index)
                used = budget_chars
            continue
        kept.add(index)
        used += cost
    out: list[str] = []
    gap = 0
    for index, passage in enumerate(passages):
        if index in kept:
            if gap:
                out.append(_OMITTED.format(n=gap))
                gap = 0
            out.append(passage)
        else:
            gap += 1
    if gap:
        out.append(_OMITTED.format(n=gap))
    return "\n\n".join(out)


@dataclass
class FittedContext:
    upstream: dict[str, str]
    memory: str
    tokens: int
    # Names of the sections that had to be compressed ("memory", "step:<id>").
    compressed: list[str] = field(default_factory=list)


def fit_step_context(
    *,
    budget_tokens: int,
    instruction: str,
    goal: str,
    memory: str,
    upstream: dict[str, str],
    chars_per_token: int = 4,
) -> FittedContext:
    """Compresses memory and upstream outputs until instruction + goal +
    memory + upstream fit ``budget_tokens`` (best effort: the fixed part
    alone may exceed it, in which case only the variable part shrinks to
    its floors)."""
    est = lambda text: estimate_tokens(text, chars_per_token) if text else 0  # noqa: E731
    fixed = est(instruction) + est(goal)
    sections = {"memory": memory, **{f"step:{k}": v for k, v in upstream.items()}}
    total = fixed + sum(est(v) for v in sections.values())
    compressed: list[str] = []
    if total > budget_tokens:
        # Memory is auxiliary and goes first; then upstream outputs, the
        # largest first. Each shrinks no lower than its floor.
        order = ["memory"] + sorted(
            (k for k in sections if k != "memory"), key=lambda k: -est(sections[k])
        )
        for name in order:
            text = sections[name]
            if not text or total <= budget_tokens:
                continue
            over = total - budget_tokens
            target = max(est(text) - over, _MIN_SECTION_TOKENS)
            if target >= est(text):
                continue
            sections[name] = compress_text(text, target, instruction or goal, chars_per_token)
            if name == "memory" and "<memory>" in text and "</memory>" not in sections[name]:
                sections[name] += "\n</memory>"  # keep the data delimiters intact
            total = fixed + sum(est(v) for v in sections.values())
            compressed.append(name)
    return FittedContext(
        upstream={k.removeprefix("step:"): v for k, v in sections.items() if k != "memory"},
        memory=sections["memory"],
        tokens=total,
        compressed=compressed,
    )
