"""Signed, retried, idempotent outbound webhooks.

Flow
----
* ``emit_event`` runs in the CALLER's transaction (like notifications and
  audit entries): it inserts one ``pending`` delivery per matching active
  endpoint, so an event exists if and only if the state change that caused
  it committed. ``(endpoint_id, event_id)`` is unique, so emitting twice is
  harmless.
* ``deliver_due`` (a Celery beat task) claims due deliveries with
  ``FOR UPDATE SKIP LOCKED`` and a lease, sends them, and records the
  outcome. PostgreSQL is the queue and the history; nothing durable lives
  in Redis. A worker that dies mid-send leaves the lease to expire and the
  delivery is simply retried (at-least-once -- receivers de-duplicate on
  ``X-Webhook-Id``, which is stable across retries and redelivery).
* Failed attempts back off exponentially; after ``webhook_max_attempts``
  the delivery is ``failed`` (the dead-letter state, visible in history
  and redeliverable by the owner). An endpoint whose deliveries keep
  dying is auto-disabled.

Security
--------
* Payloads are signed ``HMAC-SHA256(secret, f"{timestamp}.{body}")`` in
  ``X-Webhook-Signature: t=<ts>,v1=<hex>``; receivers should reject old
  timestamps (replay) and compare in constant time.
* Targets must be public HTTPS hosts: URLs are validated on registration
  AND every attempt re-resolves the host, refuses non-public addresses and
  connects to the vetted IP (DNS-rebinding safe); redirects are not
  followed.
* Payload data is passed through the event sanitizer; responses are never
  stored beyond a status code and a short error.
"""
import asyncio
import builtins  # the class below defines a method named `list`
import hashlib
import hmac
import json
import secrets
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from fastapi import Request
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.policy import BrowserPolicyError, is_public_ip, validate_url
from app.code.crypto import decrypt_token, encrypt_token
from app.core.config import Settings, get_settings
from app.core.event_payload_sanitizer import sanitize_event_payload, sanitize_text
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.core.webhook_events import ALL, TEST_EVENT, is_valid_subscription
from app.domain.developer.models import WebhookDelivery, WebhookEndpoint
from app.services.audit_service import AuditService

logger = get_logger(__name__)

SIGNATURE_TOLERANCE_SECONDS = 300
_BACKOFF_SECONDS = (10, 60, 300, 1800, 7200, 21600, 43200)  # then the last value


# --- signing ------------------------------------------------------------------------------------
def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return mac.hexdigest()


def signature_header(secret: str, timestamp: int, body: bytes) -> str:
    return f"t={timestamp},v1={sign(secret, timestamp, body)}"


def verify_signature(
    secret: str, header: str, body: bytes, *, now: float | None = None,
    tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """Reference verifier (mirrored in both SDKs)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
        candidate = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        return False
    return hmac.compare_digest(sign(secret, ts, body), candidate)


def backoff_seconds(attempts_made: int) -> int:
    return _BACKOFF_SECONDS[min(max(attempts_made, 1), len(_BACKOFF_SECONDS)) - 1]


def envelope_body(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


# --- emitting (caller's transaction) ------------------------------------------------------------
async def emit_event(
    session: AsyncSession, user_id: int, event_type: str, data: dict, *,
    event_id: str | None = None, sanitize_as: str = "webhook",
) -> int:
    """Queues ``event_type`` for every active endpoint of ``user_id`` that
    subscribes to it. Returns how many deliveries were created."""
    endpoints = (
        await session.execute(
            select(WebhookEndpoint.id, WebhookEndpoint.event_types).where(
                WebhookEndpoint.user_id == user_id, WebhookEndpoint.is_active.is_(True)
            )
        )
    ).all()
    targets = [eid for eid, types in endpoints if ALL in types or event_type in types]
    if not targets:
        return 0
    event_id = event_id or f"evt_{uuid.uuid4().hex}"
    envelope = {
        "id": event_id,
        "type": event_type,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data": sanitize_event_payload(sanitize_as, data),
    }
    stmt = (
        pg_insert(WebhookDelivery)
        .values(
            [
                {"endpoint_id": eid, "user_id": user_id, "event_id": event_id,
                 "event_type": event_type, "payload": envelope}
                for eid in targets
            ]
        )
        .on_conflict_do_nothing(constraint="uq_webhook_deliveries_endpoint_event")
    )
    result = await session.execute(stmt)
    return result.rowcount or 0


async def emit_message_event(session: AsyncSession, message_id: int, event_type: str) -> None:
    """Announces a message reaching a terminal state. Called from the
    message state transition so every path (worker, recovery, cancel)
    emits exactly once -- the id is deterministic per message and type."""
    from app.domain.conversations.models import Conversation, Message

    row = (
        await session.execute(
            select(Message.conversation_id, Message.content, Message.error, Conversation.user_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Message.id == message_id)
        )
    ).first()
    if row is None:
        return
    conversation_id, content, error, user_id = row
    # Reduced to the message's own known fields by the sanitizer's
    # "message_update" profile: the reply is the owner's own content and is
    # delivered whole, with configured platform secrets still removed.
    data: dict = {"id": message_id, "conversation_id": conversation_id, "role": "assistant"}
    if event_type == "message.completed":
        data.update(status="completed", content=content or "")
    else:
        data.update(status="failed", error=(sanitize_text(error or "") or "")[:300])
    await emit_event(
        session, user_id, event_type, data,
        event_id=f"msg_{message_id}_{event_type}", sanitize_as="message_update",
    )


# --- registration & management ------------------------------------------------------------------
def validate_endpoint_url(url: str) -> str:
    try:
        return validate_url(url, allow_http=False)
    except BrowserPolicyError as exc:
        raise ValidationAppError(f"Invalid webhook URL: {exc}") from exc


def validate_subscriptions(types: list[str]) -> list[str]:
    bad = sorted({t for t in types if not is_valid_subscription(t)})
    if bad:
        raise ValidationAppError(f"Unknown event types: {', '.join(bad)}")
    return sorted(set(types))


class WebhookService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._s = session
        self._settings = settings or get_settings()
        self._audit = AuditService(session)

    async def _get(self, user_id: int, endpoint_id: int) -> WebhookEndpoint:
        row = (
            await self._s.execute(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.id == endpoint_id, WebhookEndpoint.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Webhook endpoint not found")
        return row

    async def get(self, user_id: int, endpoint_id: int) -> WebhookEndpoint:
        return await self._get(user_id, endpoint_id)

    async def list(self, user_id: int) -> list[WebhookEndpoint]:
        result = await self._s.execute(
            select(WebhookEndpoint).where(WebhookEndpoint.user_id == user_id).order_by(WebhookEndpoint.id)
        )
        return list(result.scalars().all())

    async def create(
        self, user_id: int, *, url: str, event_types: builtins.list[str], description: str,
        request: Request | None = None,
    ) -> tuple[WebhookEndpoint, str]:
        existing = len(await self.list(user_id))
        if existing >= self._settings.webhook_max_endpoints_per_user:
            raise ConflictError(
                f"At most {self._settings.webhook_max_endpoints_per_user} webhook endpoints are allowed."
            )
        secret = new_secret()
        endpoint = WebhookEndpoint(
            user_id=user_id, url=validate_endpoint_url(url), description=description,
            event_types=validate_subscriptions(event_types),
            secret_encrypted=encrypt_token(self._settings, secret), secret_hint=f"…{secret[-4:]}",
        )
        self._s.add(endpoint)
        await self._s.flush()
        await self._audit.record(
            "webhook.create", actor_user_id=user_id, resource_type="webhook_endpoint",
            resource_id=endpoint.id, details={"host": urlsplit(endpoint.url).hostname}, request=request,
        )
        return endpoint, secret

    async def update(
        self, user_id: int, endpoint_id: int, *, url: str | None, event_types: builtins.list[str] | None,
        description: str | None, is_active: bool | None, request: Request | None = None,
    ) -> WebhookEndpoint:
        endpoint = await self._get(user_id, endpoint_id)
        if url is not None:
            endpoint.url = validate_endpoint_url(url)
        if event_types is not None:
            endpoint.event_types = validate_subscriptions(event_types)
        if description is not None:
            endpoint.description = description
        if is_active is not None:
            endpoint.is_active = is_active
            if is_active:  # re-enabling clears the auto-disable state
                endpoint.disabled_reason = None
                endpoint.consecutive_failures = 0
        await self._audit.record(
            "webhook.update", actor_user_id=user_id, resource_type="webhook_endpoint",
            resource_id=endpoint.id, request=request,
        )
        return endpoint

    async def rotate_secret(
        self, user_id: int, endpoint_id: int, request: Request | None = None
    ) -> tuple[WebhookEndpoint, str]:
        endpoint = await self._get(user_id, endpoint_id)
        secret = new_secret()
        endpoint.secret_encrypted = encrypt_token(self._settings, secret)
        endpoint.secret_hint = f"…{secret[-4:]}"
        await self._audit.record(
            "webhook.rotate_secret", actor_user_id=user_id, resource_type="webhook_endpoint",
            resource_id=endpoint.id, request=request,
        )
        return endpoint, secret

    async def delete(self, user_id: int, endpoint_id: int, request: Request | None = None) -> None:
        endpoint = await self._get(user_id, endpoint_id)
        await self._s.delete(endpoint)
        await self._audit.record(
            "webhook.delete", actor_user_id=user_id, resource_type="webhook_endpoint",
            resource_id=endpoint_id, request=request,
        )

    async def list_deliveries(
        self, user_id: int, endpoint_id: int, *, before_id: int | None, limit: int, status: str | None
    ) -> builtins.list[WebhookDelivery]:
        await self._get(user_id, endpoint_id)
        stmt = select(WebhookDelivery).where(
            WebhookDelivery.endpoint_id == endpoint_id, WebhookDelivery.user_id == user_id
        )
        if before_id is not None:
            stmt = stmt.where(WebhookDelivery.id < before_id)
        if status is not None:
            stmt = stmt.where(WebhookDelivery.status == status)
        result = await self._s.execute(stmt.order_by(WebhookDelivery.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def redeliver(
        self, user_id: int, endpoint_id: int, delivery_id: int, request: Request | None = None
    ) -> WebhookDelivery:
        await self._get(user_id, endpoint_id)
        delivery = (
            await self._s.execute(
                select(WebhookDelivery).where(
                    WebhookDelivery.id == delivery_id,
                    WebhookDelivery.endpoint_id == endpoint_id,
                    WebhookDelivery.user_id == user_id,
                ).with_for_update()
            )
        ).scalar_one_or_none()
        if delivery is None:
            raise NotFoundError("Delivery not found")
        if delivery.status == "pending":
            raise ConflictError("That delivery is still pending")
        delivery.status = "pending"
        delivery.attempts = 0
        delivery.next_attempt_at = datetime.now(timezone.utc)
        delivery.last_error = None
        await self._audit.record(
            "webhook.redeliver", actor_user_id=user_id, resource_type="webhook_delivery",
            resource_id=delivery.id, request=request,
        )
        return delivery

    async def send_test(self, user_id: int, endpoint_id: int) -> WebhookDelivery:
        endpoint = await self._get(user_id, endpoint_id)
        event_id = f"evt_{uuid.uuid4().hex}"
        envelope = {
            "id": event_id, "type": TEST_EVENT,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "data": {"message": "Test event from AI Agent Platform"},
        }
        delivery = WebhookDelivery(
            endpoint_id=endpoint.id, user_id=user_id, event_id=event_id,
            event_type=TEST_EVENT, payload=envelope,
        )
        self._s.add(delivery)
        await self._s.flush()
        return delivery


# --- delivery -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class SendResult:
    status_code: int | None
    error: str | None
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300


Sender = Callable[[str, dict[str, str], bytes], Awaitable[SendResult]]


async def _resolve_public(host: str) -> str:
    """The first address of ``host``, only if EVERY address is public."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise BrowserPolicyError("Host name could not be resolved") from exc
    addresses = [i[4][0] for i in infos]
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise BrowserPolicyError("Host resolves to a non-public address")
    return addresses[0]


async def http_send(url: str, headers: dict[str, str], body: bytes) -> SendResult:
    """Posts to a vetted public IP, keeping the original Host and TLS server
    name, without following redirects."""
    started = time.monotonic()

    def _ms() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        checked = validate_url(url, allow_http=False)
        host = urlsplit(checked).hostname or ""
        try:
            import ipaddress

            ipaddress.ip_address(host.strip("[]"))
            ip = host.strip("[]")
        except ValueError:
            ip = await _resolve_public(host)
        parts = urlsplit(checked)
        target = parts._replace(netloc=f"[{ip}]" if ":" in ip else ip).geturl()
        timeout = get_settings().webhook_request_timeout_seconds
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.post(
                target, content=body, headers={**headers, "Host": host},
                extensions={"sni_hostname": host},
            )
        return SendResult(response.status_code, None if response.is_success else f"HTTP {response.status_code}", _ms())
    except BrowserPolicyError as exc:
        return SendResult(None, f"Blocked: {exc}"[:300], _ms())
    except httpx.TimeoutException:
        return SendResult(None, "Timed out", _ms())
    except httpx.HTTPError as exc:
        return SendResult(None, f"Connection error: {type(exc).__name__}", _ms())


def build_request(endpoint_secret: str, delivery: WebhookDelivery, attempt: int) -> tuple[dict[str, str], bytes]:
    body = envelope_body(delivery.payload)
    ts = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "AIAgentPlatform-Webhooks/1",
        "X-Webhook-Id": delivery.event_id,
        "X-Webhook-Event": delivery.event_type,
        "X-Webhook-Delivery": str(delivery.id),
        "X-Webhook-Attempt": str(attempt),
        "X-Webhook-Signature": signature_header(endpoint_secret, ts, body),
    }
    return headers, body


async def _claim_due(session: AsyncSession, limit: int, lease_seconds: int) -> list[tuple[int, int]]:
    """Leases due deliveries. Returns [(delivery_id, attempt_number)]."""
    now = datetime.now(timezone.utc)
    rows = (
        await session.execute(
            select(WebhookDelivery.id)
            .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
            .where(
                WebhookDelivery.status == "pending",
                WebhookDelivery.next_attempt_at <= now,
                WebhookEndpoint.is_active.is_(True),
            )
            .order_by(WebhookDelivery.next_attempt_at)
            .limit(limit)
            .with_for_update(of=WebhookDelivery, skip_locked=True)
        )
    ).scalars().all()
    if not rows:
        return []
    updated = (
        await session.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id.in_(rows))
            .values(
                attempts=WebhookDelivery.attempts + 1,
                next_attempt_at=now + timedelta(seconds=lease_seconds),
            )
            .returning(WebhookDelivery.id, WebhookDelivery.attempts)
        )
    ).all()
    await session.commit()
    return [(i, a) for i, a in updated]


async def _attempt(session_factory, delivery_id: int, attempt: int, sender: Sender, settings: Settings) -> None:
    async with session_factory() as session:
        row = (
            await session.execute(
                select(WebhookDelivery, WebhookEndpoint)
                .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
                .where(WebhookDelivery.id == delivery_id)
            )
        ).first()
        if row is None:
            return
        delivery, endpoint = row
        try:
            secret = decrypt_token(settings, endpoint.secret_encrypted)
        except Exception:  # noqa: BLE001 - undecryptable secret: fail the delivery, keep the worker alive
            result = SendResult(None, "Signing secret unavailable; rotate the endpoint secret", 0)
        else:
            headers, body = build_request(secret, delivery, attempt)
            result = await sender(endpoint.url, headers, body)

        now = datetime.now(timezone.utc)
        values: dict = {
            "last_status_code": result.status_code,
            "last_error": result.error,
            "last_duration_ms": result.duration_ms,
        }
        if result.ok:
            values.update(status="succeeded", delivered_at=now)
            await session.execute(
                update(WebhookEndpoint).where(WebhookEndpoint.id == endpoint.id).values(consecutive_failures=0)
            )
        elif attempt >= settings.webhook_max_attempts:
            values.update(status="failed")
            failures = endpoint.consecutive_failures + 1
            ep_values: dict = {"consecutive_failures": failures}
            if failures >= settings.webhook_disable_after_failed_deliveries and endpoint.is_active:
                ep_values.update(
                    is_active=False,
                    disabled_reason=f"Disabled after {failures} consecutive failed deliveries",
                )
                logger.warning("webhook_endpoint_auto_disabled", extra={"endpoint_id": endpoint.id})
            await session.execute(
                update(WebhookEndpoint).where(WebhookEndpoint.id == endpoint.id).values(**ep_values)
            )
        else:
            values["next_attempt_at"] = now + timedelta(seconds=backoff_seconds(attempt))
        await session.execute(
            update(WebhookDelivery).where(WebhookDelivery.id == delivery_id).values(**values)
        )
        await session.commit()


async def deliver_due(sender: Sender | None = None, *, session_factory=None) -> int:
    """Sends every due delivery once. Returns how many were attempted.

    Runs in a Celery run_async() loop: by default it uses a NullPool engine
    owned by that loop, never the process-wide pooled engine (a pooled
    asyncpg connection from an earlier task's loop fails with "attached to
    a different loop")."""
    if session_factory is None:
        from app.database.session import worker_session_factory

        async with worker_session_factory() as factory:
            return await _deliver_due(sender, factory)
    return await _deliver_due(sender, session_factory)


async def _deliver_due(sender: Sender | None, factory) -> int:
    settings = get_settings()
    sender = sender or http_send
    async with factory() as session:
        claimed = await _claim_due(
            session, settings.webhook_dispatch_batch_size, settings.webhook_attempt_lease_seconds
        )
    gate = asyncio.Semaphore(10)

    async def _one(delivery_id: int, attempt: int) -> None:
        async with gate:
            try:
                await _attempt(factory, delivery_id, attempt, sender, settings)
            except Exception:  # noqa: BLE001 - the lease expires and the delivery is retried
                logger.exception("webhook_attempt_crashed", extra={"delivery_id": delivery_id})

    await asyncio.gather(*(_one(i, a) for i, a in claimed))
    return len(claimed)


async def purge_old_deliveries(session_factory=None) -> int:
    """Celery task body; defaults to a loop-owned NullPool engine (see deliver_due)."""
    if session_factory is None:
        from app.database.session import worker_session_factory

        async with worker_session_factory() as factory:
            return await purge_old_deliveries(factory)
    cutoff = datetime.now(timezone.utc) - timedelta(days=get_settings().webhook_delivery_retention_days)
    async with session_factory() as session:
        result = await session.execute(
            delete(WebhookDelivery).where(
                WebhookDelivery.status != "pending", WebhookDelivery.created_at < cutoff
            )
        )
        await session.commit()
        return result.rowcount or 0
