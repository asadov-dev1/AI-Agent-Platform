"""Durable progress events for one chat execution attempt.

The worker reports what it is doing by appending to the execution's
event log (``execution_events``). Each event is committed on its own, at
the moment it happens: that commit is what makes progress *live* -- the
SSE stream and the history API only ever read committed rows -- and
*durable* -- an event survives the worker dying a moment later.

Payloads are sanitized by ExecutionEventRepository; nothing here needs
to (or should) pre-filter them.
"""
import time
import uuid

from sqlalchemy import select

from app.core.event_payload_sanitizer import configured_secret_literals, scrub_configured_secrets
from app.domain.conversations.models import Execution
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.workers.execution_recovery import ExecutionLeaseLost


class ExecutionProgress:
    """Appends and commits progress events for one execution."""

    def __init__(self, session, execution_id: int):
        self._session = session
        self._events = ExecutionEventRepository(session)
        self._execution_id = execution_id

    @property
    def session(self):
        return self._session

    @property
    def execution_id(self) -> int:
        return self._execution_id

    async def append(self, event_type: str, payload: dict) -> int:
        """Adds an event to the caller's open transaction (no commit) --
        for events that must commit atomically with a state change."""
        return await self._events.append(
            self._execution_id,
            event_type,
            {"execution_id": self._execution_id, **payload},
        )

    async def emit(self, event_type: str, payload: dict) -> int:
        """Appends an event and commits it immediately."""
        sequence = await self.append(event_type, payload)
        await self._session.commit()
        return sequence

    async def assert_owned(self, recovery_count: int) -> None:
        """Raises ExecutionLeaseLost unless the execution is still
        ``running`` under the claim identified by ``recovery_count``.

        The row is locked FOR KEY SHARE, so a cancel or re-queue cannot
        commit between this check and the caller's next commit: an event
        appended right after it belongs to a claim that was live when it
        was written. Used before work that has side effects (a streamed
        reply chunk, the next orchestration specialist) so a cancelled or
        re-queued attempt stops there instead of at its next heartbeat.
        """
        row = (
            await self._session.execute(
                select(Execution.status, Execution.recovery_count)
                .where(Execution.id == self._execution_id)
                .with_for_update(key_share=True)
            )
        ).one_or_none()
        if row is None or row.status != "running" or row.recovery_count != recovery_count:
            await self._session.rollback()
            raise ExecutionLeaseLost(
                f"execution {self._execution_id} is no longer running under this claim"
            )


class ToolCallRecorder:
    """Records tool activity as ``tool_started`` and
    ``tool_completed`` / ``tool_failed`` events.

    It is passed to the agents as their ``on_tool_call`` callback: calling
    it reports a finished tool call, the contract that callback always
    had. BaseAgent additionally calls ``started`` right before it runs a
    tool. A start and its outcome share one ``call_index`` so a reader
    can pair them. A call that is rejected before it runs (tool not
    permitted for the agent) has no start, only a ``tool_failed``.
    """

    def __init__(self, progress: ExecutionProgress, recovery_count: int | None = None):
        self._progress = progress
        # The claim's fencing token. When set, every tool start first checks
        # that this attempt still owns a running execution, so a tool (and
        # its side effects) never starts after the user cancelled or the
        # reaper re-queued the execution -- the attempt stops right there
        # (ExecutionLeaseLost) instead of at its next heartbeat.
        self._recovery_count = recovery_count
        self._call_count = 0
        self._running: tuple[int, float] | None = None

    async def started(self, tool_id: str, arguments) -> None:
        if self._recovery_count is not None:
            await self._progress.assert_owned(self._recovery_count)
        self._call_count += 1
        self._running = (self._call_count, time.monotonic())
        await self._progress.emit(
            "tool_started",
            {
                "tool_id": tool_id,
                "call_index": self._call_count,
                "arguments": arguments,
            },
        )

    async def __call__(self, tool_id: str, arguments, result, succeeded: bool) -> None:
        if self._running is not None:
            call_index, started_at = self._running
            duration_ms: int | None = int((time.monotonic() - started_at) * 1000)
            self._running = None
        else:
            self._call_count += 1
            call_index, duration_ms = self._call_count, None
        await self._progress.emit(
            "tool_completed" if succeeded else "tool_failed",
            {
                "tool_id": tool_id,
                "call_index": call_index,
                "arguments": arguments,
                "result": result,
                "error": None if succeeded else result,
                "duration_ms": duration_ms,
            },
        )


def _unsafe_tail_length(text: str, literals: tuple[str, ...]) -> int:
    """Length of the longest suffix of ``text`` that is a proper prefix of
    a configured secret literal: text that may still turn into a secret
    once more arrives, so it must not be written yet."""
    longest = 0
    for literal in literals:
        for size in range(min(len(literal) - 1, len(text)), longest, -1):
            if text.endswith(literal[:size]):
                longest = size
                break
    return longest


class ReplyStreamRecorder:
    """The worker's TextStream (app/clients/llm/base.py): persists the
    reply text the provider streams as durable ``reply_delta`` events.

    Event payload: ``{segment, offset, text}``.

    * ``segment`` identifies one streaming completion. Every LLM round,
      fallback model, retry and recovered attempt starts a new one; a
      reader shows the text of the newest segment only, and the final
      ``message_update`` replaces it with the persisted reply.
    * ``offset`` is where ``text`` starts within the segment's text, so a
      reader can drop a duplicate or detect a gap without trusting
      delivery order or count (the durable log replays on resume).

    Writes are coalesced: the first fragment of a segment is written at
    once (time to first token), later ones at most every
    ``flush_interval_ms``, and the remainder at ``end()``. Each write
    first checks, under the execution row lock that append() takes
    anyway, that this attempt still owns a running execution; if it was
    cancelled or re-queued the write is abandoned and ExecutionLeaseLost
    stops the attempt right away instead of at the next heartbeat.
    """

    def __init__(self, progress: ExecutionProgress, recovery_count: int, flush_interval_ms: int):
        self._progress = progress
        self._recovery_count = recovery_count
        self._interval = flush_interval_ms / 1000
        self._literals = configured_secret_literals()
        self._segment = ""
        self._raw: list[str] = []
        self._sent = 0
        self._last_flush: float | None = None
        self.segments = 0
        self.events_written = 0

    async def begin(self) -> None:
        self._segment = uuid.uuid4().hex[:16]
        self._raw = []
        self._sent = 0
        self._last_flush = None
        self.segments += 1

    async def delta(self, text: str) -> None:
        self._raw.append(text)
        now = time.monotonic()
        if self._last_flush is None or now - self._last_flush >= self._interval:
            await self._flush(final=False)

    async def end(self) -> None:
        await self._flush(final=True)

    async def _flush(self, final: bool) -> None:
        text = scrub_configured_secrets("".join(self._raw))
        safe_end = len(text) if final else len(text) - _unsafe_tail_length(text, self._literals)
        if safe_end <= self._sent:
            return
        await self._assert_owned()
        await self._progress.emit(
            "reply_delta",
            {"segment": self._segment, "offset": self._sent, "text": text[self._sent:safe_end]},
        )
        self._sent = safe_end
        self._last_flush = time.monotonic()
        self.events_written += 1

    async def _assert_owned(self) -> None:
        await self._progress.assert_owned(self._recovery_count)
