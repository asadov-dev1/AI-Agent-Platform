"""Web Push delivery for notifications.

Delivery is best-effort and never part of the notification transaction:
it is scheduled after the notification commits, failures are logged, and
an expired subscription (404/410) deactivates only that device's push.
Native FCM/APNs delivery lives in native_push.py and follows the same
rules; a dead token clears only that device's push credentials.
"""
import asyncio
import json
from contextlib import asynccontextmanager

from sqlalchemy import event

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import get_session_factory, new_worker_session_context
from app.repositories.device_repository import DeviceRepository
from app.services import native_push

logger = get_logger(__name__)
_tasks: set[asyncio.Task] = set()


def push_enabled() -> bool:
    """Web Push (VAPID) is configured."""
    s = get_settings()
    return bool(s.vapid_public_key and s.vapid_private_key and s.vapid_subject)


def _providers() -> tuple[str, ...]:
    out = []
    if push_enabled():
        out.append("webpush")
    if native_push.fcm_enabled():
        out.append("fcm")
    if native_push.apns_enabled():
        out.append("apns")
    return tuple(out)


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


async def _deliver(device, title: str, body: str, url: str, payload: str) -> str:
    if device.push_provider == "fcm":
        return await native_push.send_fcm(device.push_token or "", title, body, url)
    if device.push_provider == "apns":
        return await native_push.send_apns(device.push_token or "", title, body, url)
    try:
        subscription = json.loads(device.push_token or "")
    except ValueError:
        return native_push.FAILED
    status = await asyncio.to_thread(_send_one, subscription, payload)
    if status is None:
        return native_push.OK
    return native_push.INVALID_TOKEN if status in (404, 410) else native_push.FAILED


@asynccontextmanager
async def _session():
    """API process: the pooled engine (one long-lived loop). Celery worker:
    a NullPool engine created and disposed inside this loop -- a pooled
    asyncpg connection must never cross into a run_async() loop."""
    from app.workers.async_bridge import in_worker_loop

    if in_worker_loop.get():
        async with new_worker_session_context() as session:
            yield session
    else:
        async with get_session_factory()() as session:
            yield session


async def dispatch(user_id: int, title: str, body: str, url: str) -> None:
    providers = _providers()
    if not providers:
        return
    if "webpush" in providers:
        try:
            import pywebpush  # noqa: F401
        except ImportError:
            logger.warning("push_skipped_pywebpush_missing")
            providers = tuple(p for p in providers if p != "webpush")
    title, body = title[:120], body[:200]
    payload = json.dumps({"title": title, "body": body, "url": url})
    async with _session() as session:
        repo = DeviceRepository(session)
        for device in await repo.push_targets(user_id, providers):
            result = await _deliver(device, title, body, url, payload)
            if result == native_push.INVALID_TOKEN:
                await repo.clear_push(device)
            elif result == native_push.FAILED:
                logger.warning("push_failed", extra={"device_id": device.id, "provider": device.push_provider})
        await session.commit()


def schedule_after_commit(session, user_id: int, title: str, body: str, url: str) -> None:
    """Queue a push to fire once, only if the surrounding transaction commits."""
    if not _providers():
        return

    def _fire(_sync_session) -> None:
        task = asyncio.get_running_loop().create_task(dispatch(user_id, title, body, url))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)

    event.listen(session.sync_session, "after_commit", _fire, once=True)


async def drain(timeout: float) -> None:
    """Wait (bounded) for this loop's scheduled pushes. A Celery task's loop
    is torn down by asyncio.run() on return, which would cancel them
    mid-query; an abandoned push is cancelled here, inside the live loop,
    so its session and engine still close cleanly."""
    loop = asyncio.get_running_loop()  # threads pool: other threads own other loops
    pending = [t for t in list(_tasks) if not t.done() and t.get_loop() is loop]
    if not pending:
        return
    _done, still = await asyncio.wait(pending, timeout=timeout)
    if still:
        logger.warning("push_send_abandoned", extra={"count": len(still)})
        for t in still:
            t.cancel()
        await asyncio.gather(*still, return_exceptions=True)
