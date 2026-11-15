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

from app.repositories.execution_event_repository import ExecutionEventRepository


class ExecutionProgress:
    """Appends and commits progress events for one execution."""

    def __init__(self, session, execution_id: int):
        self._session = session
        self._events = ExecutionEventRepository(session)
        self._execution_id = execution_id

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

    def __init__(self, progress: ExecutionProgress):
        self._progress = progress
        self._call_count = 0
        self._running: tuple[int, float] | None = None

    async def started(self, tool_id: str, arguments) -> None:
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
