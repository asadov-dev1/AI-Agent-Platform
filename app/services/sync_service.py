"""Maintenance for the cross-device sync feed."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.core.config import get_settings
from app.database.session import new_worker_session_context
from app.domain.devices.models import SyncTombstone


async def purge_expired_tombstones() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=get_settings().sync_tombstone_retention_days)
    async with new_worker_session_context() as session:
        result = await session.execute(delete(SyncTombstone).where(SyncTombstone.deleted_at < cutoff))
        await session.commit()
        return result.rowcount
