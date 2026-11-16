from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.media.models import MediaAsset, MediaPreference


class MediaRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add_asset(self, **fields) -> MediaAsset:
        asset = MediaAsset(**fields)
        self._session.add(asset)
        await self._session.flush()
        return asset

    async def get_by_file(self, file_id: int) -> MediaAsset | None:
        result = await self._session.execute(
            select(MediaAsset)
            .where(MediaAsset.file_id == file_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def update_asset(self, file_id: int, **values) -> None:
        await self._session.execute(
            update(MediaAsset).where(MediaAsset.file_id == file_id).values(**values)
        )

    async def count_since(self, user_id: int, since: datetime) -> int:
        result = await self._session.execute(
            select(func.count()).select_from(MediaAsset).where(
                MediaAsset.user_id == user_id, MediaAsset.created_at >= since
            )
        )
        return int(result.scalar_one())

    async def get_preferences(self, user_id: int) -> MediaPreference:
        """The stored row, or an unsaved default (never written on read)."""
        row = await self._session.get(MediaPreference, user_id)
        return row or MediaPreference(
            user_id=user_id, allow_external_processing=True,
            delete_source_after_processing=False, tts_voice=None,
        )

    async def save_preferences(self, user_id: int, **values) -> MediaPreference:
        await self._session.execute(
            insert(MediaPreference)
            .values(user_id=user_id, **values)
            .on_conflict_do_update(index_elements=["user_id"], set_={**values, "updated_at": func.now()})
        )
        await self._session.flush()
        row = await self._session.get(MediaPreference, user_id)
        await self._session.refresh(row)
        return row
