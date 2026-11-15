"""Token-aware chat context management (Master Spec Sec. 50: "Do not
load unlimited history into model context").

Strategy: keep the most recent messages, dropping the oldest first,
until the estimated token budget is met. This is deterministic (same
input always produces the same output) and provider-agnostic (uses a
character-based estimate rather than a specific tokenizer -- see
config.py's chars_per_token_estimate for why).

Deliberately NOT implemented: summarization of dropped history. That
would require an LLM call of its own (cost, latency, another failure
mode) and there is no current evidence that simple truncation is
insufficient for this platform's actual conversation lengths -- adding
summarization now would be solving a problem that hasn't been
observed, not the one that has (Sec. 50 lists "summarization" and
"compaction" as alternatives, not requirements; truncation is the
simplest strategy that satisfies "do not load unlimited history").
"""
from app.clients.llm.base import ChatMessage


def estimate_tokens(text: str, chars_per_token: int) -> int:
    return max(1, len(text) // chars_per_token)


def truncate_history_to_token_budget(
    messages: list[ChatMessage],
    max_tokens: int,
    chars_per_token: int = 4,
) -> list[ChatMessage]:
    """Returns a suffix of `messages` (most recent messages, in
    original chronological order) whose estimated total token count
    does not exceed max_tokens.

    Always keeps at least the single most recent message, even if its
    estimated size alone exceeds the budget -- an agent must have
    something to respond to; a token-budget-caused empty history would
    be a worse failure than slightly exceeding the budget once.
    """
    if not messages:
        return []

    kept_reversed: list[ChatMessage] = []
    total_tokens = 0

    for message in reversed(messages):
        message_tokens = estimate_tokens(message["content"], chars_per_token)
        if kept_reversed and total_tokens + message_tokens > max_tokens:
            break
        kept_reversed.append(message)
        total_tokens += message_tokens

    return list(reversed(kept_reversed))
