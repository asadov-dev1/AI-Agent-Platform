import re
from dataclasses import dataclass

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.knowledge.models import MemoryEntityLink
from app.domain.memory.models import Memory

_WORD_RE = re.compile(r"[^\W_]{3,}", re.UNICODE)
_MAX_QUERY_TERMS = 16
# HNSW candidate list size for memory vector queries (pgvector default 40).
# The index is shared by all users: with the default, an isolated true
# neighbour among thousands of other users' clustered vectors was missed
# entirely (reproduced in tests/integration/test_memory_retrieval_quality.py
# ::test_retrieval_under_a_large_collection with the index path forced);
# 100 still missed it intermittently (2 of 3 runs); 200 found it in 8 of 8.
HNSW_EF_SEARCH = 200
# Function words carry no topic. The full-text index uses the 'simple'
# configuration (no stopword list, so any language works), which means a
# query word like "what" or "the" would otherwise match almost every
# memory and drown real matches in noise.
QUERY_STOPWORDS = frozenset(
    """
    the and for with that this these those from into onto over under about above below
    are was were been being has have had having does did doing done can could should
    would will shall may might must not nor but yet any all some each every few more most
    other such own same than too very just also only then there here when where which who
    whom whose what why how its it's our ours your yours their theirs them they she her hers
    his him you thing things get got know tell please
    user users
    """.split()
)


def text_query_terms(query: str) -> list[str]:
    """Distinct lowercase word tokens (letters/digits only, length >= 3,
    not a function word) of ``query``. Only these ever reach to_tsquery,
    so no user text can be interpreted as tsquery syntax."""
    seen: list[str] = []
    for word in _WORD_RE.findall(query.lower()):
        if word in QUERY_STOPWORDS:
            continue
        if word not in seen:
            seen.append(word)
        if len(seen) >= _MAX_QUERY_TERMS:
            break
    return seen


@dataclass(frozen=True)
class MemoryContext:
    """Where a recall happens. A memory is visible only if its scope
    matches: user-wide memories always; project memories inside that
    project; workspace memories inside any project of that workspace;
    agent memories only to that agent."""

    user_id: int
    project_id: int | None = None
    workspace_id: int | None = None
    agent_id: str | None = None


class MemoryRepository:
    """Every query is scoped to one user and, for recall, to a
    ``MemoryContext``."""

    def __init__(self, session: AsyncSession):
        self._session = session

    @staticmethod
    def _visible(ctx: MemoryContext):
        """Conditions selecting the memories a recall in ``ctx`` may see:
        owned by the user, active, unexpired, and scoped to ``ctx``."""
        scopes = [Memory.scope == "user"]
        if ctx.project_id is not None:
            scopes.append(and_(Memory.scope == "project", Memory.project_id == ctx.project_id))
        if ctx.workspace_id is not None:
            scopes.append(and_(Memory.scope == "workspace", Memory.workspace_id == ctx.workspace_id))
        if ctx.agent_id is not None:
            agent_project = (
                Memory.project_id.is_(None)
                if ctx.project_id is None
                else or_(Memory.project_id.is_(None), Memory.project_id == ctx.project_id)
            )
            scopes.append(and_(Memory.scope == "agent", Memory.agent_id == ctx.agent_id, agent_project))
        return [
            Memory.user_id == ctx.user_id,
            Memory.status == "active",
            or_(Memory.expires_at.is_(None), Memory.expires_at > func.now()),
            or_(*scopes),
        ]

    async def _tune_hnsw(self) -> None:
        # Iterative scan keeps scanning until the per-user filtered limit is
        # met; a larger ef_search keeps isolated neighbours reachable.
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        await self._session.execute(text(f"SET LOCAL hnsw.ef_search = {int(HNSW_EF_SEARCH)}"))

    async def add(self, **fields) -> Memory:
        memory = Memory(**fields)
        self._session.add(memory)
        await self._session.flush()
        return memory

    async def get_owned(
        self, memory_id: int, user_id: int, *, for_update: bool = False
    ) -> Memory | None:
        statement = select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
        if for_update:
            # populate_existing: a row already in the session is refreshed
            # with the values read under the lock, not served stale.
            statement = statement.with_for_update().execution_options(populate_existing=True)
        result = await self._session.execute(statement)
        return result.scalar_one_or_none()

    async def find_duplicate(
        self,
        user_id: int,
        project_id: int | None,
        content_hash: str,
        *,
        scope: str = "user",
        workspace_id: int | None = None,
        agent_id: str | None = None,
    ) -> Memory | None:
        """An active memory with identical content in exactly this scope."""
        statement = select(Memory).where(
            Memory.user_id == user_id,
            Memory.content_hash == content_hash,
            Memory.status != "superseded",
            Memory.scope == scope,
            Memory.project_id.is_(None) if project_id is None else Memory.project_id == project_id,
            Memory.workspace_id.is_(None) if workspace_id is None else Memory.workspace_id == workspace_id,
            Memory.agent_id.is_(None) if agent_id is None else Memory.agent_id == agent_id,
        )
        result = await self._session.execute(statement.order_by(Memory.id).limit(1))
        return result.scalar_one_or_none()

    async def count_for_user(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id, Memory.status != "superseded"
            )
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
        scope: str | None = None,
        tier: str | None = None,
        status: str | None = "active",
        certainty: str | None = None,
    ) -> list[Memory]:
        """``status=None`` lists every status."""
        statement = select(Memory).where(Memory.user_id == user_id)
        if project_id is not None:
            statement = statement.where(Memory.project_id == project_id)
        for column, value in (
            (Memory.kind, kind), (Memory.scope, scope), (Memory.tier, tier),
            (Memory.status, status), (Memory.certainty, certainty),
        ):
            if value is not None:
                statement = statement.where(column == value)
        if before_id is not None:
            statement = statement.where(Memory.id < before_id)
        result = await self._session.execute(statement.order_by(Memory.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def get_many_owned(self, ids: list[int], user_id: int) -> list[Memory]:
        if not ids:
            return []
        result = await self._session.execute(
            select(Memory).where(Memory.id.in_(ids), Memory.user_id == user_id)
        )
        return list(result.scalars().all())

    async def iter_owned(self, user_id: int, *, after_id: int, limit: int) -> list[Memory]:
        """Every status, oldest first -- for export."""
        result = await self._session.execute(
            select(Memory)
            .where(Memory.user_id == user_id, Memory.id > after_id)
            .order_by(Memory.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def recent_active(self, user_id: int, *, limit: int) -> list[Memory]:
        """Newest active memories (consolidation scan window)."""
        result = await self._session.execute(
            select(Memory)
            .where(Memory.user_id == user_id, Memory.status == "active")
            .order_by(Memory.id.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def nearest_in_scope(
        self,
        *,
        user_id: int,
        embedding: list[float],
        scope: str,
        project_id: int | None,
        workspace_id: int | None,
        agent_id: str | None,
        exclude_id: int | None = None,
        max_distance: float,
        limit: int = 5,
    ) -> list[tuple[Memory, float]]:
        """Active memories of the user in exactly this scope whose
        embedding is within ``max_distance`` of ``embedding``."""
        await self._tune_hnsw()
        distance = Memory.embedding.cosine_distance(embedding)
        conditions = [
            Memory.user_id == user_id,
            Memory.status == "active",
            Memory.scope == scope,
            Memory.project_id.is_(None) if project_id is None else Memory.project_id == project_id,
            Memory.workspace_id.is_(None) if workspace_id is None else Memory.workspace_id == workspace_id,
            Memory.agent_id.is_(None) if agent_id is None else Memory.agent_id == agent_id,
            Memory.embedding.is_not(None),
        ]
        if exclude_id is not None:
            conditions.append(Memory.id != exclude_id)
        result = await self._session.execute(
            select(Memory, distance.label("distance")).where(*conditions).order_by(distance).limit(limit)
        )
        return [(m, float(d)) for m, d in result.all() if d is not None and d <= max_distance]

    async def archive_expired(self, user_id: int | None = None) -> int:
        """Active memories whose expiry has passed become archived
        (recoverable by the user); nothing is deleted."""
        statement = (
            update(Memory)
            .where(Memory.status == "active", Memory.expires_at.is_not(None), Memory.expires_at <= func.now())
            .values(status="archived")
            .execution_options(synchronize_session=False)
        )
        if user_id is not None:
            statement = statement.where(Memory.user_id == user_id)
        result = await self._session.execute(statement)
        return result.rowcount

    async def archive_episodic_older_than(self, user_id: int, days: int) -> int:
        result = await self._session.execute(
            update(Memory)
            .where(
                Memory.user_id == user_id,
                Memory.status == "active",
                Memory.tier == "episodic",
                Memory.created_at < func.now() - text(f"interval '{int(days)} days'"),
            )
            .values(status="archived")
            .execution_options(synchronize_session=False)
        )
        return result.rowcount

    async def list_stale(self, user_id: int, *, limit: int) -> list[Memory]:
        """Active memories that have not been updated or recalled for
        two half-lives of their tier (timeless kinds excepted): candidates
        the user may want to refresh or archive."""
        from app.memory.scoring import HALF_LIFE_DAYS, TIMELESS_KINDS

        old_enough = or_(
            *[
                and_(
                    Memory.tier == tier,
                    Memory.updated_at < func.now() - text(f"interval '{int(days * 2)} days'"),
                    or_(
                        Memory.last_accessed_at.is_(None),
                        Memory.last_accessed_at < func.now() - text(f"interval '{int(days * 2)} days'"),
                    ),
                )
                for tier, days in HALF_LIFE_DAYS.items()
            ]
        )
        result = await self._session.execute(
            select(Memory)
            .where(
                Memory.user_id == user_id,
                Memory.status == "active",
                Memory.kind.not_in(TIMELESS_KINDS),
                old_enough,
            )
            .order_by(Memory.updated_at)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def without_embedding(self, user_id: int, *, limit: int) -> list[Memory]:
        result = await self._session.execute(
            select(Memory)
            .where(Memory.user_id == user_id, Memory.status != "superseded", Memory.embedding.is_(None))
            .order_by(Memory.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def memories_for_entities(
        self, ctx: MemoryContext, entity_ids: list[int], limit: int
    ) -> list[tuple[Memory, int]]:
        """Visible memories linked to any of ``entity_ids``; the int is
        how many of those entities the memory mentions."""
        if not entity_ids:
            return []
        mentions = func.count(MemoryEntityLink.entity_id)
        result = await self._session.execute(
            select(Memory, mentions.label("mentions"))
            .join(MemoryEntityLink, MemoryEntityLink.memory_id == Memory.id)
            .where(MemoryEntityLink.entity_id.in_(entity_ids), *self._visible(ctx))
            .group_by(Memory.id)
            .order_by(mentions.desc(), Memory.id.desc())
            .limit(limit)
        )
        return [(m, int(n)) for m, n in result.all()]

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
        ctx: MemoryContext,
        embedding: list[float],
        limit: int,
        max_distance: float,
    ) -> list[tuple[Memory, float]]:
        """Nearest memories by cosine distance, closest first."""
        # The HNSW index is shared by all users, so a plain index scan can
        # return fewer than ``limit`` rows after the user filter. Iterative
        # scan keeps scanning until the filtered limit is met.
        await self._tune_hnsw()
        distance = Memory.embedding.cosine_distance(embedding)
        result = await self._session.execute(
            select(Memory, distance.label("distance"))
            .where(*self._visible(ctx), Memory.embedding.is_not(None))
            .order_by(distance)
            .limit(limit)
        )
        return [(m, float(d)) for m, d in result.all() if d is not None and d <= max_distance]

    async def search_text(
        self, ctx: MemoryContext, query: str, limit: int
    ) -> list[tuple[Memory, float]]:
        """Full-text matches (any query word), best rank first. Words of
        five or more characters also match as prefixes (deploy matches
        deploys/deployment): the 'simple' configuration does not stem."""
        terms = text_query_terms(query)
        if not terms:
            return []
        # Safe: every term is letters/digits only (text_query_terms).
        tsquery = func.to_tsquery(
            "simple", " | ".join(f"{t}:*" if len(t) >= 5 else t for t in terms)
        )
        rank = func.ts_rank(Memory.content_tsv, tsquery)
        result = await self._session.execute(
            select(Memory, rank.label("rank"))
            .where(*self._visible(ctx), Memory.content_tsv.op("@@")(tsquery))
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
