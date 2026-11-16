from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.developer.models import ApiKey

_LAST_USED_THROTTLE = timedelta(minutes=1)


class ApiKeyRepository:
    """Owner-scoped, except ``get_by_hash`` which is the authentication
    lookup (the hash itself is the credential)."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, key: ApiKey) -> ApiKey:
        self._session.add(key)
        await self._session.flush()
        return key

    async def get_by_hash(self, key_hash: str) -> ApiKey | None:
        result = await self._session.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
        return result.scalar_one_or_none()

    async def get(self, user_id: int, key_id: int) -> ApiKey | None:
        result = await self._session.execute(
            select(ApiKey).where(ApiKey.user_id == user_id, ApiKey.id == key_id)
        )
        return result.scalar_one_or_none()

    async def list_for_user(self, user_id: int) -> list[ApiKey]:
        result = await self._session.execute(
            select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.id.desc()).limit(200)
        )
        return list(result.scalars().all())

    async def count_active(self, user_id: int) -> int:
        now = datetime.now(timezone.utc)
        result = await self._session.execute(
            select(func.count())
            .select_from(ApiKey)
            .where(
                ApiKey.user_id == user_id,
                ApiKey.revoked_at.is_(None),
                (ApiKey.expires_at.is_(None)) | (ApiKey.expires_at > now),
            )
        )
        return int(result.scalar_one())

    async def touch(self, key_id: int, ip: str | None) -> None:
        """Records use, at most once a minute per key (a write per request
        would turn every read into a row update)."""
        now = datetime.now(timezone.utc)
        await self._session.execute(
            update(ApiKey)
            .where(
                ApiKey.id == key_id,
                (ApiKey.last_used_at.is_(None)) | (ApiKey.last_used_at < now - _LAST_USED_THROTTLE),
            )
            .values(last_used_at=now, last_used_ip=ip)
        )
