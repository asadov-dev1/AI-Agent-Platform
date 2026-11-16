from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.research.models import (
    ResearchClaim,
    ResearchSession,
    ResearchSource,
)
from app.domain.workflows.models import LIVE_RUN_STATUSES, WorkflowRun

_MAX_PROVENANCE = 20


class ResearchRepository:
    """Research sessions, their source libraries and claims. Every read
    that serves a user is scoped by ``owner_id``."""

    def __init__(self, session: AsyncSession):
        self._session = session

    # --- sessions ---------------------------------------------------------------
    async def add(self, **fields) -> ResearchSession:
        row = ResearchSession(**fields)
        self._session.add(row)
        await self._session.flush()
        return row

    async def get_owned(self, research_id: int, owner_id: int) -> ResearchSession | None:
        result = await self._session.execute(
            select(ResearchSession)
            .where(ResearchSession.id == research_id, ResearchSession.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_run(self, run_id: int) -> ResearchSession | None:
        result = await self._session.execute(
            select(ResearchSession)
            .where(ResearchSession.run_id == run_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_owned(
        self, owner_id: int, before_id: int | None, limit: int, q: str | None = None
    ) -> list[tuple[ResearchSession, WorkflowRun | None]]:
        statement = (
            select(ResearchSession, WorkflowRun)
            .outerjoin(WorkflowRun, WorkflowRun.id == ResearchSession.run_id)
            .where(ResearchSession.owner_id == owner_id)
        )
        if before_id is not None:
            statement = statement.where(ResearchSession.id < before_id)
        if q:
            pattern = f"%{q.replace('%', r'\%').replace('_', r'\_')}%"
            statement = statement.where(
                ResearchSession.title.ilike(pattern) | ResearchSession.question.ilike(pattern)
            )
        result = await self._session.execute(statement.order_by(ResearchSession.id.desc()).limit(limit))
        return [(row[0], row[1]) for row in result.all()]

    async def count_active(self, owner_id: int) -> int:
        result = await self._session.execute(
            select(func.count(ResearchSession.id))
            .join(WorkflowRun, WorkflowRun.id == ResearchSession.run_id)
            .where(ResearchSession.owner_id == owner_id, WorkflowRun.status.in_(LIVE_RUN_STATUSES))
        )
        return int(result.scalar_one())

    async def delete(self, research: ResearchSession) -> None:
        await self._session.delete(research)
        await self._session.flush()

    # --- sources --------------------------------------------------------------------
    async def count_sources(self, research_id: int) -> int:
        result = await self._session.execute(
            select(func.count(ResearchSource.id)).where(ResearchSource.research_id == research_id)
        )
        return int(result.scalar_one())

    async def source_counts(self, research_ids: list[int]) -> dict[int, int]:
        if not research_ids:
            return {}
        result = await self._session.execute(
            select(ResearchSource.research_id, func.count(ResearchSource.id))
            .where(ResearchSource.research_id.in_(research_ids))
            .group_by(ResearchSource.research_id)
        )
        return {row[0]: int(row[1]) for row in result.all()}

    async def get_source_by_hash(self, research_id: int, url_hash: str) -> ResearchSource | None:
        result = await self._session.execute(
            select(ResearchSource)
            .where(ResearchSource.research_id == research_id, ResearchSource.url_hash == url_hash)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def upsert_source(
        self,
        *,
        research_id: int,
        owner_id: int,
        url: str,
        canonical_url: str,
        url_hash: str,
        domain: str,
        title: str,
        published_at: datetime | None,
        snippet: str,
        content: str | None,
        content_hash: str | None,
        provenance: dict,
        max_sources: int,
        carried_from_id: int | None = None,
    ) -> tuple[ResearchSource | None, bool]:
        """Adds a source or merges a rediscovery into the existing row
        (keeps the best title/date/snippet/text, appends provenance).
        Returns (row, created); (None, False) when the library is full."""
        existing = await self.get_source_by_hash(research_id, url_hash)
        if existing is not None:
            if title and not existing.title:
                existing.title = title[:500]
            if published_at is not None and existing.published_at is None:
                existing.published_at = published_at
            if len(snippet) > len(existing.snippet or ""):
                existing.snippet = snippet
            if content is not None and not existing.fetched:
                existing.content, existing.content_hash, existing.fetched = content, content_hash, True
            existing.provenance = [*existing.provenance, provenance][-_MAX_PROVENANCE:]
            await self._session.flush()
            return existing, False
        if await self.count_sources(research_id) >= max_sources:
            return None, False
        row = ResearchSource(
            research_id=research_id,
            owner_id=owner_id,
            url=url[:2000],
            canonical_url=canonical_url,
            url_hash=url_hash,
            domain=domain[:255],
            title=title[:500],
            published_at=published_at,
            snippet=snippet,
            content=content,
            content_hash=content_hash,
            fetched=content is not None,
            carried_from_id=carried_from_id,
            provenance=[provenance],
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
        except IntegrityError:  # lost a race for the same URL: merge instead
            existing = await self.get_source_by_hash(research_id, url_hash)
            return existing, False
        return row, True

    async def list_sources(self, research_id: int, owner_id: int) -> list[ResearchSource]:
        result = await self._session.execute(
            select(ResearchSource)
            .where(ResearchSource.research_id == research_id, ResearchSource.owner_id == owner_id)
            .order_by(ResearchSource.id)
        )
        return list(result.scalars().all())

    async def search_sources(
        self,
        owner_id: int,
        *,
        q: str | None,
        research_id: int | None,
        domain: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[ResearchSource]:
        statement = select(ResearchSource).where(ResearchSource.owner_id == owner_id)
        if research_id is not None:
            statement = statement.where(ResearchSource.research_id == research_id)
        if domain:
            statement = statement.where(ResearchSource.domain == domain.lower())
        if before_id is not None:
            statement = statement.where(ResearchSource.id < before_id)
        if q:
            statement = statement.where(
                ResearchSource.search_tsv.op("@@")(func.websearch_to_tsquery("simple", q))
            )
        result = await self._session.execute(statement.order_by(ResearchSource.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def copy_sources(self, from_id: int, to_id: int, owner_id: int, max_sources: int) -> int:
        """Carries a previous research's library into an update. Rows keep
        their text and provenance and are marked ``carried_from_id``."""
        copied = 0
        for source in await self.list_sources(from_id, owner_id):
            if copied >= max_sources:
                break
            self._session.add(
                ResearchSource(
                    research_id=to_id,
                    owner_id=owner_id,
                    url=source.url,
                    canonical_url=source.canonical_url,
                    url_hash=source.url_hash,
                    domain=source.domain,
                    title=source.title,
                    published_at=source.published_at,
                    snippet=source.snippet,
                    content=source.content,
                    content_hash=source.content_hash,
                    fetched=source.fetched,
                    carried_from_id=from_id,
                    provenance=[
                        {"carried_from": from_id, "source_id": source.id},
                        *source.provenance[-(_MAX_PROVENANCE - 1) :],
                    ],
                    retrieved_at=source.retrieved_at,
                )
            )
            copied += 1
        await self._session.flush()
        return copied

    # --- claims ---------------------------------------------------------------------------
    async def replace_claims(self, research_id: int, owner_id: int, rows: list[dict]) -> list[ResearchClaim]:
        await self._session.execute(delete(ResearchClaim).where(ResearchClaim.research_id == research_id))
        claims = [ResearchClaim(research_id=research_id, owner_id=owner_id, **row) for row in rows]
        self._session.add_all(claims)
        await self._session.flush()
        return claims

    async def list_claims(self, research_id: int, owner_id: int) -> list[ResearchClaim]:
        result = await self._session.execute(
            select(ResearchClaim)
            .where(ResearchClaim.research_id == research_id, ResearchClaim.owner_id == owner_id)
            .order_by(ResearchClaim.id)
        )
        return list(result.scalars().all())

    async def search_claims(
        self,
        owner_id: int,
        *,
        q: str | None,
        research_id: int | None,
        status: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[ResearchClaim]:
        statement = select(ResearchClaim).where(ResearchClaim.owner_id == owner_id)
        if research_id is not None:
            statement = statement.where(ResearchClaim.research_id == research_id)
        if status:
            statement = statement.where(ResearchClaim.status == status)
        if before_id is not None:
            statement = statement.where(ResearchClaim.id < before_id)
        if q:
            statement = statement.where(
                ResearchClaim.search_tsv.op("@@")(func.websearch_to_tsquery("simple", q))
            )
        result = await self._session.execute(statement.order_by(ResearchClaim.id.desc()).limit(limit))
        return list(result.scalars().all())
