from app.agents.context_manager import estimate_tokens, truncate_history_to_token_budget


def _msg(role: str, content: str) -> dict:
    return {"role": role, "content": content}


def test_estimate_tokens_is_deterministic_and_uses_char_ratio():
    assert estimate_tokens("a" * 40, chars_per_token=4) == 10
    assert estimate_tokens("", chars_per_token=4) == 1  # never zero


def test_empty_history_returns_empty():
    assert truncate_history_to_token_budget([], max_tokens=100) == []


def test_small_history_under_budget_is_unchanged():
    history = [_msg("user", "hi"), _msg("assistant", "hello there")]
    result = truncate_history_to_token_budget(history, max_tokens=1000)
    assert result == history


def test_large_history_is_truncated_keeping_most_recent():
    # Each message ~25 tokens (100 chars / 4). Budget of 60 tokens
    # should keep roughly the last 2 messages, not the first ones.
    history = [_msg("user", f"message number {i} " + "x" * 90) for i in range(10)]
    result = truncate_history_to_token_budget(history, max_tokens=60, chars_per_token=4)

    assert len(result) < len(history)
    # The KEPT messages must be a contiguous suffix (most recent),
    # not an arbitrary subset.
    assert result == history[-len(result):]
    # The oldest message must have been dropped.
    assert history[0] not in result


def test_truncation_preserves_chronological_order():
    history = [_msg("user", "first " + "x" * 40), _msg("assistant", "second " + "x" * 40)]
    result = truncate_history_to_token_budget(history, max_tokens=1000)
    assert result[0]["content"].startswith("first")
    assert result[1]["content"].startswith("second")


def test_always_keeps_at_least_the_most_recent_message_even_if_oversized():
    huge_message = _msg("user", "x" * 100000)
    history = [_msg("user", "short"), huge_message]
    result = truncate_history_to_token_budget(history, max_tokens=10, chars_per_token=4)

    assert result == [huge_message]  # never returns an empty list
