"""Web Push delivery for notifications.

Delivery is best-effort and never part of the notification transaction:
it is scheduled after the notification commits, failures are logged, and
an expired subscription (404/410) deactivates only that device's push.
Native (FCM/APNs) tokens are stored but not dispatched here.
"""
import asyncio
import json

from sqlalchemy import event

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import get_session_factory
from app.repositories.device_repository import DeviceRepository

logger = get_logger(__name__)
_tasks: set[asyncio.Task] = set()


def push_enabled() -> bool:
    s = get_settings()
    return bool(s.vapid_public_key and s.vapid_private_key and s.vapid_subject)


def _send_one(subscription: dict, payload: str) -> int | None:
    """Blocking; run in a thread. Returns an HTTP status on failure."""
    from pywebpush import WebPushException, webpush

    s = get_settings()
    try:
        webpush(
            subscription_info=subscription,
            data=payload,
            vapid_private_key=s.vapid_private_key,
            vapid_claims={"sub": s.vapid_subject},
            ttl=3600,
        )
    except WebPushException as exc:
        return getattr(exc.response, "status_code", 0) or 0
    return None


async def dispatch(user_id: int, title: str, body: str, url: str) -> None:
    if not push_enabled():
        return
    try:
        import pywebpush  # noqa: F401
    except ImportError:
        logger.warning("push_skipped_pywebpush_missing")
        return
    payload = json.dumps({"title": title[:120], "body": body[:200], "url": url})
    async with get_session_factory()() as session:
        repo = DeviceRepository(session)
        for device in await repo.push_targets(user_id):
            try:
                subscription = json.loads(device.push_token or "")
            except ValueError:
                continue
            status = await asyncio.to_thread(_send_one, subscription, payload)
            if status in (404, 410):
                await repo.revoke(device)
            elif status is not None:
                logger.warning("push_failed", extra={"device_id": device.id, "status": status})
        await session.commit()


def schedule_after_commit(session, user_id: int, title: str, body: str, url: str) -> None:
    """Queue a push to fire once, only if the surrounding transaction commits."""
    if not push_enabled():
        return

    def _fire(_sync_session) -> None:
        task = asyncio.get_running_loop().create_task(dispatch(user_id, title, body, url))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)

    event.listen(session.sync_session, "after_commit", _fire, once=True)
