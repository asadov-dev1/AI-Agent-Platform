"""Notifications: list, unread count, mark read, and a live SSE stream.

The stream and the list read the same ``notifications`` rows, so they
cannot disagree, and a client that was offline simply resumes from the
id of the last notification it saw (``Last-Event-ID`` / ``?after_id=``).
"""
import asyncio
import json
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query, Request
from fastapi.params import Param
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.cache import stream_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, RateLimitExceededError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import get_db_session, get_session_factory
from app.domain.users.models import User
from app.repositories.notification_repository import NotificationRepository
from app.schemas.notifications import NotificationResponse, UnreadCountResponse

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
logger = get_logger(__name__)

POLL_INTERVAL_SECONDS = 2.0
MAX_STREAM_SECONDS = 300
_BATCH = 50

NotificationIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def _payload(notification) -> dict:
    return NotificationResponse.model_validate(notification).model_dump(mode="json")


@router.get("", response_model=list[NotificationResponse])
async def list_notifications(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    unread_only: bool = False,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[NotificationResponse]:
    items = await NotificationRepository(session).list_page(
        current_user.id, before_id=before_id, limit=limit, unread_only=unread_only
    )
    return [NotificationResponse.model_validate(n) for n in items]


@router.get("/unread-count", response_model=UnreadCountResponse)
async def unread_count(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UnreadCountResponse:
    return UnreadCountResponse(
        unread=await NotificationRepository(session).unread_count(current_user.id)
    )


@router.post("/read-all", response_model=UnreadCountResponse)
async def mark_all_read(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UnreadCountResponse:
    await NotificationRepository(session).mark_read(current_user.id)
    await session.commit()
    return UnreadCountResponse(unread=0)


@router.post("/{notification_id}/read", response_model=UnreadCountResponse)
async def mark_read(
    notification_id: NotificationIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UnreadCountResponse:
    repo = NotificationRepository(session)
    changed = await repo.mark_read(current_user.id, notification_id)
    if not changed:
        # Either not the caller's, or already read. Distinguish so that a
        # foreign id is a 404 and a repeat is an idempotent success.
        own = await repo.list_after(current_user.id, notification_id - 1, 1)
        if not own or own[0].id != notification_id:
            raise NotFoundError("Notification not found")
    await session.commit()
    return UnreadCountResponse(unread=await repo.unread_count(current_user.id))


@router.get("/stream")
async def stream_notifications(
    request: Request,
    after_id: int | None = Query(default=None, ge=0, le=POSTGRES_INTEGER_MAX),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    current_user: User = Depends(get_current_user),
) -> EventSourceResponse:
    """Server-sent events: one ``notification`` event per new
    notification (event id = notification id) and an ``unread_count``
    event whenever the count changes. Without a cursor the stream starts
    at "now"; history is served by GET /notifications."""
    explicit_after = None if isinstance(after_id, Param) else after_id
    header_value = None if isinstance(last_event_id, Param) else last_event_id
    cursor: int | None = explicit_after
    if cursor is None and header_value:
        if not (header_value.isascii() and header_value.isdecimal()) or len(header_value) > 10:
            raise ValidationAppError("Malformed Last-Event-ID")
        cursor = int(header_value)
        if cursor > POSTGRES_INTEGER_MAX:
            raise ValidationAppError("Last-Event-ID is out of range")

    user_id = current_user.id
    factory = get_session_factory()
    if cursor is None:
        async with factory() as session:
            cursor = await NotificationRepository(session).latest_id(user_id)

    stream_id = uuid.uuid4().hex
    if not await stream_limiter.acquire(
        user_id,
        stream_id,
        max_streams=get_settings().max_concurrent_streams_per_user,
        slot_lifetime_seconds=MAX_STREAM_SECONDS + 10,
    ):
        logger.warning("sse_stream_limit_reached", extra={"user_id": user_id})
        raise RateLimitExceededError(
            "Too many open streams. Close one and try again.", retry_after_seconds=5
        )

    async def event_generator():
        position = cursor
        last_unread: int | None = None
        elapsed = 0.0
        try:
            yield {"event": "stream_ready", "id": str(position), "data": json.dumps({"cursor": position})}
            while elapsed < MAX_STREAM_SECONDS:
                if await request.is_disconnected():
                    break
                async with factory() as poll_session:
                    repo = NotificationRepository(poll_session)
                    fresh = await repo.list_after(user_id, position, _BATCH)
                    unread = await repo.unread_count(user_id)
                for notification in fresh:
                    position = notification.id
                    yield {
                        "event": "notification",
                        "id": str(position),
                        "data": json.dumps(_payload(notification)),
                    }
                if unread != last_unread:
                    last_unread = unread
                    yield {
                        "event": "unread_count",
                        "id": str(position),
                        "data": json.dumps({"unread": unread}),
                    }
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                elapsed += POLL_INTERVAL_SECONDS
            yield {"event": "stream_end", "data": json.dumps({"reason": "timeout_or_disconnect"})}
        finally:
            await stream_limiter.release(user_id, stream_id)

    return EventSourceResponse(event_generator())
