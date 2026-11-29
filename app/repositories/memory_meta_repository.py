"""Versions, provenance, conflicts and settings of memories. Every query
is scoped to the owning user."""
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.memory.models import (
    Memory,
    MemoryConflict,
    MemorySettings,
    MemorySource,
    MemoryVersion,
)


class MemoryMetaRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    # --- versions -------------------------------------------------------
    async def add_version(self, memory: Memory, *, reason: str, changed_by: str) -> MemoryVersion:
        """Snapshots the memory's CURRENT state (call before changing it)."""
        row = MemoryVersion(
            memory_id=memory.id, user_id=memory.user_id, version=memory.version,
            content=memory.content, kind=memory.kind, certainty=memory.certainty,
            confidence=memory.confidence, change_reason=reason[:200], changed_by=changed_by,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def list_versions(self, memory_id: int, user_id: int) -> list[MemoryVersion]:
        result = await self._session.execute(
            select(MemoryVersion)
            .where(MemoryVersion.memory_id == memory_id, MemoryVersion.user_id == user_id)
            .order_by(MemoryVersion.version.desc())
        )
        return list(result.scalars().all())

    async def get_version(self, memory_id: int, user_id: int, version: int) -> MemoryVersion | None:
        result = await self._session.execute(
            select(MemoryVersion).where(
                MemoryVersion.memory_id == memory_id,
                MemoryVersion.user_id == user_id,
                MemoryVersion.version == version,
            )
        )
        return result.scalar_one_or_none()

    async def prune_versions(self, memory_id: int, keep: int) -> None:
        """Keeps the newest ``keep`` versions."""
        cutoff = (
            select(MemoryVersion.version)
            .where(MemoryVersion.memory_id == memory_id)
            .order_by(MemoryVersion.version.desc())
            .offset(keep)
            .limit(1)
            .scalar_subquery()
        )
        await self._session.execute(
            delete(MemoryVersion).where(
                MemoryVersion.memory_id == memory_id, MemoryVersion.version <= cutoff
            )
        )

    # --- sources --------------------------------------------------------
    async def add_source(
        self, memory_id: int, user_id: int, source_type: str, *,
        source_id: int | None = None, source_ref: str | None = None, excerpt: str | None = None,
    ) -> MemorySource:
        row = MemorySource(
            memory_id=memory_id, user_id=user_id, source_type=source_type, source_id=source_id,
            source_ref=(source_ref or None) and source_ref[:500],
            excerpt=(excerpt or None) and excerpt[:1000],
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def has_source(
        self, memory_id: int, source_type: str, source_id: int | None
    ) -> bool:
        result = await self._session.execute(
            select(func.count(MemorySource.id)).where(
                MemorySource.memory_id == memory_id,
                MemorySource.source_type == source_type,
                MemorySource.source_id.is_(None) if source_id is None else MemorySource.source_id == source_id,
            )
        )
        return result.scalar_one() > 0

    async def list_sources(self, memory_id: int, user_id: int) -> list[MemorySource]:
        result = await self._session.execute(
            select(MemorySource)
            .where(MemorySource.memory_id == memory_id, MemorySource.user_id == user_id)
            .order_by(MemorySource.id)
        )
        return list(result.scalars().all())

    async def source_exists(self, user_id: int, source_type: str, source_id: int) -> bool:
        """Has anything already been learned from this source?"""
        result = await self._session.execute(
            select(func.count(MemorySource.id)).where(
                MemorySource.user_id == user_id,
                MemorySource.source_type == source_type,
                MemorySource.source_id == source_id,
            )
        )
        return result.scalar_one() > 0

    # --- conflicts ------------------------------------------------------
    async def add_conflict(
        self, user_id: int, memory_id: int, other_id: int, reason: str
    ) -> bool:
        """Records a possible contradiction; False if the pair is known."""
        low, high = sorted((memory_id, other_id))
        result = await self._session.execute(
            pg_insert(MemoryConflict)
            .values(user_id=user_id, memory_id=low, other_memory_id=high, reason=reason[:300])
            .on_conflict_do_nothing(constraint="uq_memory_conflicts_pair")
        )
        return result.rowcount == 1

    async def list_conflicts(
        self, user_id: int, *, status: str | None = "open", limit: int = 100
    ) -> list[MemoryConflict]:
        statement = select(MemoryConflict).where(MemoryConflict.user_id == user_id)
        if status is not None:
            statement = statement.where(MemoryConflict.status == status)
        result = await self._session.execute(
            statement.order_by(MemoryConflict.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def get_conflict(self, conflict_id: int, user_id: int) -> MemoryConflict | None:
        result = await self._session.execute(
            select(MemoryConflict).where(
                MemoryConflict.id == conflict_id, MemoryConflict.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def conflicts_for_memory(self, memory_id: int, user_id: int) -> list[MemoryConflict]:
        result = await self._session.execute(
            select(MemoryConflict).where(
                MemoryConflict.user_id == user_id,
                MemoryConflict.status == "open",
                (MemoryConflict.memory_id == memory_id) | (MemoryConflict.other_memory_id == memory_id),
            )
        )
        return list(result.scalars().all())

    async def conflict_statuses_among(
        self, user_id: int, memory_ids: list[int]
    ) -> dict[tuple[int, int], str]:
        """Recorded conflict status of every pair within ``memory_ids``,
        keyed by (smaller id, larger id)."""
        if len(memory_ids) < 2:
            return {}
        result = await self._session.execute(
            select(MemoryConflict.memory_id, MemoryConflict.other_memory_id, MemoryConflict.status)
            .where(
                MemoryConflict.user_id == user_id,
                MemoryConflict.memory_id.in_(memory_ids),
                MemoryConflict.other_memory_id.in_(memory_ids),
            )
        )
        return {(a, b): status for a, b, status in result.all()}

    async def count_open_conflicts(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(MemoryConflict.id)).where(
                MemoryConflict.user_id == user_id, MemoryConflict.status == "open"
            )
        )
        return int(result.scalar_one())

    # --- settings -------------------------------------------------------
    async def get_settings(self, user_id: int) -> MemorySettings | None:
        return await self._session.get(MemorySettings, user_id)

    async def get_or_create_settings(self, user_id: int) -> MemorySettings:
        row = await self.get_settings(user_id)
        if row is None:
            await self._session.execute(
                pg_insert(MemorySettings).values(user_id=user_id).on_conflict_do_nothing()
            )
            row = await self._session.get(MemorySettings, user_id, populate_existing=True)
        return row
