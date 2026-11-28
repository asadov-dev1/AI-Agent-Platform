"""Server-Sent Events for real-time message updates and execution progress.

Why SSE over WebSocket: the data flow here is strictly one-directional
(server -> client "here's the updated message state") -- the client
never needs to send anything over this channel. SSE is simpler to
implement and operate (plain HTTP, works through standard proxies/load
balancers without special upgrade handling) and is the right-sized
tool for a one-directional notification stream. WebSocket would add
bidirectional-channel complexity this use case doesn't need.

LLM tokens are streamed: the worker requests the reply incrementally
from the provider and persists it as durable ``reply_delta`` events
(app/workers/execution_progress.py, ReplyStreamRecorder), which this
endpoint delivers like every other execution event. What it provides:

* near-real-time notification of message state changes (pending ->
  completed/failed), so the client doesn't need to poll;
* the reply text while it is generated (``reply_delta``); and
* live execution progress: every event the worker appends to the
  durable ``execution_events`` log (execution started, agent selected,
  tool started/completed/failed, contribution, completed/failed) is
  pushed as it is committed.

PostgreSQL remains the sole source of truth -- this endpoint only ever
reads committed rows; it holds no state that could diverge from the
database, and nothing here depends on Redis contents.

Wake-ups: a stream re-reads the database as soon as a Redis Pub/Sub
notification says its conversation committed an event
(app/cache/event_notifier.py), and otherwise every
``sse_fallback_poll_seconds`` (every POLL_INTERVAL_SECONDS while the
subscription is down). A notification carries no data; delivery order,
de-duplication and ownership all come from the database read, so a lost,
late or duplicated notification only changes latency.

Delivery and resume
-------------------
The stream follows, for one conversation: every execution that is still
open when the client connects, every execution created afterwards, and
any execution the client asks to resume. Per followed execution it
remembers the last delivered ``sequence`` and each poll reads
``sequence > last``. Sequences are allocated in commit order (see
ExecutionEventRepository.append), so an event committed late is never
skipped.

Every execution event carries an SSE ``id`` that encodes the whole
resume position of the stream: ``<execution_id>:<sequence>`` pairs
joined by commas (the greatest execution id in it doubles as the
"newer executions are unseen" mark). A client that reconnects with that
value -- the standard ``Last-Event-ID`` header, or the ``cursor`` query
parameter for fetch-based clients -- receives exactly the events it has
not seen: the rest of each listed execution, plus everything from
executions created while it was away. Nothing is lost and nothing
already acknowledged is repeated. The first event of every stream
(``stream_ready``) carries that id too, so a client holds a resume
position before any progress happens.

Message state changes are sent as ``message_update`` events computed
from the messages themselves on every connect, so they need no cursor.
"""
import asyncio
import json
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.params import Param
from sse_starlette.sse import EventSourceResponse

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, ConversationIdPath
from app.cache import stream_limiter
from app.cache.event_notifier import get_notifier
from app.core.config import get_settings
from app.core.event_payload_sanitizer import sanitize_event_payload, sanitize_text
from app.core.exceptions import NotFoundError, RateLimitExceededError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import get_session_factory
from app.domain.conversations.models import ExecutionEvent
from app.domain.users.models import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository

router = APIRouter(prefix="/api/v1/conversations", tags=["realtime"])
logger = get_logger(__name__)

# Poll interval while no Pub/Sub subscription is confirmed (Redis down or
# reconnecting): the pre-notification behaviour. With a healthy
# subscription, streams wake on notifications and fall back to
# settings.sse_fallback_poll_seconds.
POLL_INTERVAL_SECONDS = 0.5
MAX_STREAM_SECONDS = 120  # bounded so a forgotten client can't hold a connection forever

# Newest messages watched for status changes on each poll.
MESSAGE_WINDOW = 200
# Execution events read per poll; a longer backlog drains over several polls.
EVENT_BATCH_SIZE = 200
# Executions one stream follows at a time (the newest ones win). Also the
# most cursor entries a client may send.
MAX_TRACKED_EXECUTIONS = 20
_MAX_CURSOR_CHARS = 512

_TERMINAL_EXECUTION_STATUSES = frozenset({"completed", "failed", "cancelled"})


def _explicit(value):
    """A route parameter's value, or None when it was not supplied.

    When this route function is called directly (tests drive its real
    generator that way, see tests/api/test_realtime.py) an omitted
    parameter is still FastAPI's ``Query(...)`` / ``Header(...)`` default
    object rather than None."""
    return None if isinstance(value, Param) else value


def parse_stream_cursor(raw: str) -> dict[int, int]:
    """Parses ``"<execution_id>:<sequence>,..."`` into {execution_id:
    sequence}. ``0:0`` is valid and means "no execution seen yet".
    Raises ValidationAppError for anything malformed or out of range."""
    if len(raw) > _MAX_CURSOR_CHARS:
        raise ValidationAppError("Stream cursor is too long")
    cursor: dict[int, int] = {}
    for part in raw.split(","):
        execution_part, separator, sequence_part = part.strip().partition(":")
        # isdecimal + isascii: plain 0-9 only, no sign, no unicode digits.
        if (
            not separator
            or not (execution_part.isascii() and execution_part.isdecimal())
            or not (sequence_part.isascii() and sequence_part.isdecimal())
        ):
            raise ValidationAppError("Malformed stream cursor")
        execution_id, sequence = int(execution_part), int(sequence_part)
        if execution_id > POSTGRES_INTEGER_MAX or sequence > POSTGRES_INTEGER_MAX:
            raise ValidationAppError("Stream cursor is out of range")
        cursor[execution_id] = max(sequence, cursor.get(execution_id, 0))
    if len(cursor) > MAX_TRACKED_EXECUTIONS:
        raise ValidationAppError("Stream cursor names too many executions")
    return cursor


def format_stream_cursor(cursor: dict[int, int]) -> str:
    if not cursor:
        return "0:0"
    return ",".join(f"{execution_id}:{cursor[execution_id]}" for execution_id in sorted(cursor))


def _execution_event_data(event: ExecutionEvent) -> dict:
    """The JSON body of one execution event: its (sanitized) payload plus
    the envelope fields a client needs to order, de-duplicate and resume.
    For ``message_update`` the payload is the message itself, whose own
    ``created_at`` is kept."""
    data = sanitize_event_payload(event.event_type, event.payload)
    data.setdefault("execution_id", event.execution_id)
    data["sequence"] = event.sequence
    data["event_type"] = event.event_type
    data.setdefault("created_at", event.created_at.isoformat())
    return data


@router.get("/{conversation_id}/messages/stream")
async def stream_messages(
    conversation_id: ConversationIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    execution_id: Optional[int] = Query(None, description="Execution ID for durable replay"),
    sequence: Optional[int] = Query(None, description="Sequence cursor for replay (must be >= 0)"),
    cursor: Optional[str] = Query(
        None,
        description=(
            "Resume position: the `id` of the last SSE event received "
            "(`<execution_id>:<sequence>` pairs joined by commas)"
        ),
    ),
    last_event_id: Optional[str] = Header(None),
) -> EventSourceResponse:
    """Streams message state changes and execution progress for one
    conversation as SSE events.

    Resume (see the module docstring), in order of precedence:
    - ``cursor`` query parameter, else the ``Last-Event-ID`` header: the
      `id` of the last event received. Executions in it that are not the
      caller's are ignored.
    - ``execution_id`` + ``sequence`` (both or neither): replay that one
      execution after ``sequence``; 404 unless it is the caller's and in
      this conversation.
    Malformed or negative cursors are rejected with a validation error.
    Ownership of the conversation is verified before anything else.
    """
    factory = get_session_factory()

    exec_id = _explicit(execution_id)
    seq = _explicit(sequence)
    raw_cursor = _explicit(cursor) or _explicit(last_event_id)

    if exec_id is not None and seq is not None:
        if seq < 0:
            raise ValidationAppError("Sequence cursor must be non-negative")
    elif (exec_id is None) != (seq is None):
        raise ValidationAppError("Both execution_id and sequence must be provided together")

    requested: dict[int, int] = parse_stream_cursor(raw_cursor) if raw_cursor else {}
    if exec_id is not None:
        requested[exec_id] = max(seq, requested.get(exec_id, 0))

    async with factory() as session:
        conversation = await ConversationRepository(session).get_owned(
            conversation_id, current_user.id
        )
        if conversation is None:
            raise NotFoundError("Conversation not found")

        executions = ExecutionRepository(session)
        # Scoped to this conversation AND this user: a requested execution
        # that is someone else's (or in another conversation) is not in
        # `followed`, so none of its events can ever be read below.
        followed = dict(
            await executions.list_for_stream(
                conversation_id,
                current_user.id,
                tracked_ids=[i for i in requested if i > 0],
                after_id=None,
                include_open=True,
                limit=MAX_TRACKED_EXECUTIONS,
            )
        )
        if exec_id is not None and exec_id not in followed:
            raise NotFoundError("Execution not found")

        # Where each followed execution resumes: the client's position, or
        # the beginning for an open execution the client did not mention.
        positions: dict[int, int] = {i: requested.get(i, 0) for i in followed}

        if requested:
            # Resuming. Everything newer than the newest execution the
            # client has seen happened while it was away -- including
            # executions that already finished -- and is replayed from its
            # first event. A position naming none of the caller's
            # executions (typically "0:0") means it has seen none.
            newest_seen = max((i for i in requested if i in followed), default=0)
            for missed_id, _status in await executions.list_for_stream(
                conversation_id,
                current_user.id,
                tracked_ids=(),
                after_id=newest_seen,
                include_open=False,
                limit=MAX_TRACKED_EXECUTIONS,
            ):
                positions.setdefault(missed_id, 0)
        else:
            # A fresh stream: history is served by the executions API, so
            # only open executions (above) and future ones are followed.
            # The newest existing execution marks where "future" starts;
            # it joins the cursor at its current end so it is not replayed.
            newest_existing = await executions.latest_id_in_conversation(
                conversation_id, current_user.id
            )
            if newest_existing and newest_existing not in positions:
                positions[newest_existing] = await ExecutionEventRepository(
                    session
                ).get_max_sequence(newest_existing)

    # Each open stream costs the database a few polls a second, so the number
    # a single user may hold open is capped. Checked after the ownership
    # check so a probing client learns nothing extra about other users'
    # conversations from the limit.
    stream_id = uuid.uuid4().hex
    if not await stream_limiter.acquire(
        current_user.id,
        stream_id,
        max_streams=get_settings().max_concurrent_streams_per_user,
        slot_lifetime_seconds=MAX_STREAM_SECONDS + 10,
    ):
        logger.warning("sse_stream_limit_reached", extra={"user_id": current_user.id})
        raise RateLimitExceededError(
            "Too many open streams. Close one and try again.", retry_after_seconds=5
        )

    user_id = current_user.id

    fallback_poll = get_settings().sse_fallback_poll_seconds

    async def event_generator():
        last_seen: dict[int, str] = {}
        started = time.monotonic()
        notifier = get_notifier()
        wake = notifier.register(conversation_id)

        try:
            yield {
                "event": "stream_ready",
                "id": format_stream_cursor(positions),
                "data": json.dumps({"cursor": format_stream_cursor(positions)}),
            }

            while time.monotonic() - started < MAX_STREAM_SECONDS:
                if await request.is_disconnected():
                    logger.info(
                        "sse_client_disconnected",
                        extra={"conversation_id": conversation_id},
                    )
                    break

                # Cleared BEFORE the read: a notification for a commit
                # that lands during the read leaves it set, so the wait
                # below returns at once and nothing waits for a poll.
                wake.clear()
                async with factory() as poll_session:
                    # Statuses are read BEFORE events on purpose: an
                    # execution's terminal status commits together with
                    # its last event, so "terminal here" guarantees the
                    # event read below sees its complete log.
                    statuses = dict(
                        await ExecutionRepository(poll_session).list_for_stream(
                            conversation_id,
                            user_id,
                            tracked_ids=positions.keys(),
                            after_id=max(positions, default=0),
                            include_open=False,
                            limit=MAX_TRACKED_EXECUTIONS,
                        )
                    )
                    for new_id in statuses.keys() - positions.keys():
                        positions[new_id] = 0
                    events = await ExecutionEventRepository(poll_session).list_after_cursors(
                        {i: positions[i] for i in statuses}, limit=EVENT_BATCH_SIZE
                    )
                    messages = await MessageRepository(poll_session).list_newest(
                        conversation_id, limit=MESSAGE_WINDOW
                    )

                # Phase 1: durable execution progress, in sequence order.
                for event in events:
                    positions[event.execution_id] = event.sequence
                    yield {
                        "event": event.event_type,
                        "id": format_stream_cursor(positions),
                        "data": json.dumps(_execution_event_data(event)),
                    }

                # Stop following executions that are finished and fully
                # delivered (or gone). The newest one always stays: it is
                # the "newer executions are unseen" mark of the cursor.
                if len(events) < EVENT_BATCH_SIZE:
                    newest = max(positions, default=0)
                    for followed_id in list(positions):
                        if followed_id == newest:
                            continue
                        status = statuses.get(followed_id)
                        if status is None or status in _TERMINAL_EXECUTION_STATUSES:
                            del positions[followed_id]

                # Phase 2: message state changes.
                for message in messages:
                    previous_status = last_seen.get(message.id)
                    if previous_status != message.status:
                        last_seen[message.id] = message.status
                        yield {
                            "event": "message_update",
                            "data": json.dumps(
                                {
                                    "id": message.id,
                                    "role": message.role,
                                    "content": message.content,
                                    "status": message.status,
                                    # Failure text can quote a provider
                                    # or internal error verbatim.
                                    "error": sanitize_text(message.error),
                                }
                            ),
                        }

                if len(events) >= EVENT_BATCH_SIZE:
                    continue  # more backlog is already committed
                remaining = MAX_STREAM_SECONDS - (time.monotonic() - started)
                interval = fallback_poll if notifier.healthy else POLL_INTERVAL_SECONDS
                try:
                    await asyncio.wait_for(wake.wait(), timeout=max(0.0, min(interval, remaining)))
                except TimeoutError:
                    pass

            yield {"event": "stream_end", "data": json.dumps({"reason": "timeout_or_disconnect"})}
        finally:
            notifier.unregister(conversation_id, wake)
            await stream_limiter.release(user_id, stream_id)

    return EventSourceResponse(event_generator())
