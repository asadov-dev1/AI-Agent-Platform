"""Idempotency-Key support for POSTs that start paid, long-running work
(sending a chat message, starting a workflow or goal run).

A client that retries after a timeout sends the same ``Idempotency-Key``;
the retry gets the first request's response instead of launching a second
execution. Semantics:

* Keys are scoped per user and per operation, so one user's key can never
  collide with -- or reveal -- another user's request.
* A key reused with a different request body is refused (422): it is a
  client bug, and silently returning the other request's result would hide it.
* While the first request is still in flight a retry gets 409 (retry later).
* If the first request fails, the claim is released so the retry runs.

Durability: Redis is the store and this is deliberately EPHEMERAL -- the
dedupe window is ``_DONE_TTL`` (24h). It is a retry-safety net, not a
record of what happened; the database stays the source of truth.
"""
import hashlib
import json
from typing import Annotated, Any

from fastapi import Header

from app.cache.redis_client import get_redis
from app.core.exceptions import ConflictError, ValidationAppError

IdempotencyKeyHeader = Annotated[
    str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_-]{16,64}$")
]

_PENDING_TTL = 300  # seconds a claim survives a crashed request
_DONE_TTL = 86_400


def _fingerprint(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


class IdempotentRequest:
    """``replay = await guard.begin()``: a stored response (return it) or
    None (proceed, then ``complete(body)``; on failure ``release()``)."""

    def __init__(self, key: str | None, *, user_id: int, operation: str, payload: Any):
        self._key = f"idem:{operation}:{user_id}:{key}" if key else None
        self._fp = _fingerprint(payload)
        self._redis = get_redis() if key else None

    @property
    def active(self) -> bool:
        return self._key is not None

    async def begin(self) -> dict | None:
        if not self._key:
            return None
        claimed = await self._redis.set(
            self._key, json.dumps({"fp": self._fp, "state": "pending"}), nx=True, ex=_PENDING_TTL
        )
        if claimed:
            return None
        raw = await self._redis.get(self._key)
        if raw is None:  # expired between SET and GET: claim again once
            if await self._redis.set(
                self._key, json.dumps({"fp": self._fp, "state": "pending"}), nx=True, ex=_PENDING_TTL
            ):
                return None
            raise ConflictError("A request with this Idempotency-Key is in progress; retry shortly")
        stored = json.loads(raw)
        if stored.get("fp") != self._fp:
            raise ValidationAppError("This Idempotency-Key was already used for a different request")
        if stored.get("state") != "done":
            raise ConflictError("A request with this Idempotency-Key is in progress; retry shortly")
        return stored["body"]

    async def complete(self, body: dict) -> None:
        if self._key:
            await self._redis.set(
                self._key, json.dumps({"fp": self._fp, "state": "done", "body": body}, default=str), ex=_DONE_TTL
            )

    async def release(self) -> None:
        if self._key:
            await self._redis.delete(self._key)
