"""ReplyStreamRecorder's fragment cutting: configured secrets never leak
through streamed fragments, even when split across provider chunks, and
the sanitizer keeps reply_delta fragments verbatim otherwise."""
import pytest

from app.core.event_payload_sanitizer import REDACTED, sanitize_event_payload
from app.workers import execution_progress as module
from app.workers.execution_progress import ReplyStreamRecorder, _unsafe_tail_length

pytestmark = pytest.mark.asyncio

SECRET = "s3cr3t-literal-value-123"


class FakeProgress:
    execution_id = 1

    def __init__(self):
        self.events = []

    async def emit(self, event_type, payload):
        self.events.append(payload)
        return len(self.events)


def _recorder(monkeypatch, interval_ms=0):
    monkeypatch.setattr(module, "configured_secret_literals", lambda: (SECRET,))
    monkeypatch.setattr(
        module, "scrub_configured_secrets", lambda text: text.replace(SECRET, REDACTED)
    )
    progress = FakeProgress()
    recorder = ReplyStreamRecorder(progress, recovery_count=0, flush_interval_ms=interval_ms)

    async def owned():
        return None

    recorder._assert_owned = owned
    return recorder, progress


def test_unsafe_tail_is_the_longest_secret_prefix_suffix():
    assert _unsafe_tail_length("hello s3cr", (SECRET,)) == 4
    assert _unsafe_tail_length("hello", (SECRET,)) == 0
    assert _unsafe_tail_length("x" + SECRET[:-1], (SECRET,)) == len(SECRET) - 1


async def test_secret_split_across_chunks_is_never_emitted(monkeypatch):
    recorder, progress = _recorder(monkeypatch)
    await recorder.begin()
    for piece in ["key: s3c", "r3t-liter", "al-value-", "123 done"]:
        await recorder.delta(piece)
    await recorder.end()
    joined = "".join(e["text"] for e in progress.events)
    assert joined == f"key: {REDACTED} done"
    assert all(SECRET[:4] not in e["text"] for e in progress.events)
    offsets = [e["offset"] for e in progress.events]
    assert offsets == sorted(offsets) and offsets[0] == 0


async def test_fragments_are_coalesced_within_the_flush_interval(monkeypatch):
    recorder, progress = _recorder(monkeypatch, interval_ms=60_000)
    await recorder.begin()
    for piece in ["a", "b", "c"]:
        await recorder.delta(piece)
    await recorder.end()
    # First fragment at once (time to first token), the rest at end().
    assert [e["text"] for e in progress.events] == ["a", "bc"]


async def test_new_segment_restarts_offsets(monkeypatch):
    recorder, progress = _recorder(monkeypatch)
    await recorder.begin()
    await recorder.delta("one")
    await recorder.begin()
    await recorder.delta("two")
    await recorder.end()
    first, second = progress.events
    assert first["segment"] != second["segment"]
    assert (first["offset"], second["offset"]) == (0, 0)


def test_sanitizer_keeps_reply_delta_text_verbatim_and_drops_unknown_fields():
    payload = {
        "execution_id": 5, "segment": "abc", "offset": 3,
        "text": "token: abc password=hunter2 " + "x" * 5000, "extra": "dropped",
    }
    sanitized = sanitize_event_payload("reply_delta", payload)
    assert set(sanitized) == {"execution_id", "segment", "offset", "text"}
    assert sanitized["text"] == payload["text"]  # no pattern scrubbing, no truncation
