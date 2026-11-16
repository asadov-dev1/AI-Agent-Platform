import re

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.memory.models import Memory

_WORD_RE = re.compile(r"[^\W_]{3,}", re.UNICODE)
_MAX_QUERY_TERMS = 16


def text_query_terms(query: str) -> list[str]:
    """Distinct lowercase word tokens (letters/digits only, length >= 3)
    of ``query``. Only these ever reach to_tsquery, so no user text can
    be interpreted as tsquery syntax."""
    seen: list[str] = []
    for word in _WORD_RE.findall(query.lower()):
        if word not in seen:
            seen.append(word)
        if len(seen) >= _MAX_QUERY_TERMS:
            break
    return seen


class MemoryRepository:
    """Every query is scoped to one user. ``project_id`` narrows recall
    to memories that are global (NULL) or belong to that project."""

    def __init__(self, session: AsyncSession):
        self._session = session

    def _scope(self, user_id: int, project_id: int | None):
        conditions = [Memory.user_id == user_id]
        if project_id is None:
            conditions.append(Memory.project_id.is_(None))
        else:
            conditions.append(or_(Memory.project_id.is_(None), Memory.project_id == project_id))
        return conditions

    async def add(self, **fields) -> Memory:
        memory = Memory(**fields)
        self._session.add(memory)
        await self._session.flush()
        return memory

    async def get_owned(self, memory_id: int, user_id: int) -> Memory | None:
        result = await self._session.execute(
            select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def find_duplicate(
        self, user_id: int, project_id: int | None, content_hash: str
    ) -> Memory | None:
        statement = select(Memory).where(
            Memory.user_id == user_id, Memory.content_hash == content_hash
        )
        statement = statement.where(
            Memory.project_id.is_(None) if project_id is None else Memory.project_id == project_id
        )
        result = await self._session.execute(statement.limit(1))
        return result.scalar_one_or_none()

    async def count_for_user(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(Memory.id)).where(Memory.user_id == user_id)
        )
        return int(result.scalar_one())

    async def list_page(
        self,
        user_id: int,
        *,
        before_id: int | None,
        limit: int,
        project_id: int | None = None,
        kind: str | None = None,
    ) -> list[Memory]:
        statement = select(Memory).where(Memory.user_id == user_id)
        if project_id is not None:
            statement = statement.where(Memory.project_id == project_id)
        if kind is not None:
            statement = statement.where(Memory.kind == kind)
        if before_id is not None:
            statement = statement.where(Memory.id < before_id)
        result = await self._session.execute(statement.order_by(Memory.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def delete_owned(self, memory_id: int, user_id: int) -> bool:
        result = await self._session.execute(
            delete(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
        )
        return result.rowcount == 1

    async def delete_all(self, user_id: int) -> int:
        result = await self._session.execute(delete(Memory).where(Memory.user_id == user_id))
        return result.rowcount

    async def search_vector(
        self,
        user_id: int,
        project_id: int | None,
        embedding: list[float],
        limit: int,
        max_distance: float,
    ) -> list[tuple[Memory, float]]:
        """Nearest memories by cosine distance, closest first."""
        # The HNSW index is shared by all users, so a plain index scan can
        # return fewer than ``limit`` rows after the user filter. Iterative
        # scan keeps scanning until the filtered limit is met.
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        distance = Memory.embedding.cosine_distance(embedding)
        result = await self._session.execute(
            select(Memory, distance.label("distance"))
            .where(*self._scope(user_id, project_id), Memory.embedding.is_not(None))
            .order_by(distance)
            .limit(limit)
        )
        return [(m, float(d)) for m, d in result.all() if d is not None and d <= max_distance]

    async def search_text(
        self, user_id: int, project_id: int | None, query: str, limit: int
    ) -> list[tuple[Memory, float]]:
        """Full-text matches (any query word), best rank first."""
        terms = text_query_terms(query)
        if not terms:
            return []
        tsquery = func.to_tsquery("simple", " | ".join(terms))
        rank = func.ts_rank(Memory.content_tsv, tsquery)
        result = await self._session.execute(
            select(Memory, rank.label("rank"))
            .where(*self._scope(user_id, project_id), Memory.content_tsv.op("@@")(tsquery))
            .order_by(rank.desc(), Memory.id.desc())
            .limit(limit)
        )
        return [(m, float(r)) for m, r in result.all()]

    async def touch(self, memory_ids: list[int]) -> None:
        if memory_ids:
            # synchronize_session=False: the default would expire
            # last_accessed_at on the already-loaded Memory objects, and
            # reading an expired attribute needs I/O that asyncio cannot
            # do implicitly. Callers that want the new value re-read it.
            await self._session.execute(
                update(Memory)
                .where(Memory.id.in_(memory_ids))
                .values(last_accessed_at=func.now())
                .execution_options(synchronize_session=False)
            )
