"""Contradiction detection between a memory and the memories visible
alongside it. Candidate pairs come from vector neighbours (when the
memory has an embedding) and full-text matches; the verdict is the
deterministic, explainable check in app/memory/conflicts.py. Detection
only records a ``memory_conflicts`` row -- nothing is changed or
deleted until the user resolves it."""
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.memory.models import Memory
from app.memory.conflicts import find_contradiction
from app.repositories.memory_meta_repository import MemoryMetaRepository
from app.repositories.memory_repository import MemoryContext, MemoryRepository

_CANDIDATES = 12


class MemoryConflictDetector:
    def __init__(self, session: AsyncSession, settings: Settings):
        self._settings = settings
        self._repo = MemoryRepository(session)
        self._meta = MemoryMetaRepository(session)

    async def scan(self, memory: Memory) -> int:
        """Flags contradictions between ``memory`` and its neighbours.
        Returns how many new conflicts were recorded."""
        ctx = MemoryContext(
            memory.user_id, memory.project_id, memory.workspace_id, memory.agent_id
        )
        neighbours: dict[int, Memory] = {}
        if memory.embedding is not None:
            for other, _ in await self._repo.search_vector(
                ctx, list(memory.embedding), _CANDIDATES, self._settings.memory_conflict_distance
            ):
                neighbours[other.id] = other
        for other, _ in await self._repo.search_text(ctx, memory.content, _CANDIDATES):
            neighbours.setdefault(other.id, other)
        recorded = 0
        for other in neighbours.values():
            if other.id == memory.id:
                continue
            verdict = find_contradiction(memory.content, other.content)
            if verdict is not None and await self._meta.add_conflict(
                memory.user_id, memory.id, other.id, verdict.reason
            ):
                recorded += 1
        return recorded
