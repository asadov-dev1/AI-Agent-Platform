"""Optimistic concurrency for edits that can race across devices.

A client that loaded a resource sends back the ``updated_at`` it saw as
``expected_updated_at``. If the row changed since (another device saved
first), the edit is refused with 409 instead of silently overwriting it;
the client reloads and reapplies. Omitting the field keeps the previous
last-write-wins behaviour for existing clients.
"""
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


async def ensure_unmodified(session: AsyncSession, row, expected: datetime | None, what: str) -> None:
    """Locks ``row`` for the rest of the transaction (so two concurrent
    edits cannot both pass the check) and compares its ``updated_at``."""
    if expected is None:
        return
    await session.refresh(row, attribute_names=["updated_at"], with_for_update=True)
    if row.updated_at is None or _utc(row.updated_at) != _utc(expected):
        raise ConflictError(f"This {what} was changed elsewhere; reload it and reapply your edit")
