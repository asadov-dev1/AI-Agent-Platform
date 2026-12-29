"""Documentation pages and changelog entries managed by super admins.

Draft/publish model: saving updates the draft on ``content_entries`` and
appends an immutable ``content_revisions`` row (version n+1). Publishing
pins ``published_version`` to a specific revision; the public API serves
that revision's text, never an unpublished draft. Restoring copies an
old revision forward as a new version (history is never rewritten).

Bodies are Markdown rendered by the frontend's existing sanitising
renderer (no raw HTML), so stored content cannot inject script.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.domain.platform.models import ContentEntry, ContentRevision


def entry_view(entry: ContentEntry) -> dict:
    return {
        "id": entry.id, "kind": entry.kind, "slug": entry.slug, "title": entry.title,
        "summary": entry.summary, "body": entry.body, "version": entry.version,
        "published_version": entry.published_version, "published_at": entry.published_at,
        "updated_at": entry.updated_at, "created_at": entry.created_at,
    }


class ContentService:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def list(self, kind: str | None = None) -> list[dict]:
        stmt = select(ContentEntry).order_by(ContentEntry.kind, ContentEntry.updated_at.desc()).limit(500)
        if kind:
            stmt = stmt.where(ContentEntry.kind == kind)
        return [entry_view(e) for e in (await self._session.execute(stmt)).scalars()]

    async def _get(self, entry_id: int) -> ContentEntry:
        entry = await self._session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError("Content entry not found")
        return entry

    async def create(self, kind: str, slug: str, title: str, summary: str, body: str, actor_id: int) -> ContentEntry:
        exists = await self._session.execute(
            select(ContentEntry.id).where(ContentEntry.kind == kind, ContentEntry.slug == slug)
        )
        if exists.first() is not None:
            raise ConflictError("An entry with this slug already exists")
        entry = ContentEntry(kind=kind, slug=slug, title=title, summary=summary, body=body, version=1, updated_by=actor_id)
        self._session.add(entry)
        await self._session.flush()
        self._session.add(ContentRevision(entry_id=entry.id, version=1, title=title, summary=summary, body=body, created_by=actor_id))
        await self._session.flush()
        return entry

    async def save(self, entry_id: int, title: str, summary: str, body: str, expected_version: int, actor_id: int) -> ContentEntry:
        entry = await self._get(entry_id)
        # Optimistic concurrency: two editors never silently overwrite.
        if entry.version != expected_version:
            raise ConflictError(f"Edited by someone else (now version {entry.version}); reload first")
        entry.version += 1
        entry.title, entry.summary, entry.body, entry.updated_by = title, summary, body, actor_id
        self._session.add(ContentRevision(
            entry_id=entry.id, version=entry.version, title=title, summary=summary, body=body, created_by=actor_id
        ))
        await self._session.flush()
        return entry

    async def publish(self, entry_id: int, version: int | None) -> ContentEntry:
        entry = await self._get(entry_id)
        target = version or entry.version
        found = await self._session.execute(
            select(ContentRevision.id).where(ContentRevision.entry_id == entry.id, ContentRevision.version == target)
        )
        if found.first() is None:
            raise NotFoundError("Revision not found")
        entry.published_version = target
        entry.published_at = datetime.now(timezone.utc)
        await self._session.flush()
        return entry

    async def unpublish(self, entry_id: int) -> ContentEntry:
        entry = await self._get(entry_id)
        entry.published_version, entry.published_at = None, None
        await self._session.flush()
        return entry

    async def revisions(self, entry_id: int) -> list[dict]:
        await self._get(entry_id)
        rows = await self._session.execute(
            select(ContentRevision).where(ContentRevision.entry_id == entry_id).order_by(ContentRevision.version.desc())
        )
        return [
            {"version": r.version, "title": r.title, "summary": r.summary, "body": r.body,
             "created_by": r.created_by, "created_at": r.created_at}
            for r in rows.scalars()
        ]

    async def restore(self, entry_id: int, version: int, actor_id: int) -> ContentEntry:
        entry = await self._get(entry_id)
        rev = (await self._session.execute(
            select(ContentRevision).where(ContentRevision.entry_id == entry_id, ContentRevision.version == version)
        )).scalar_one_or_none()
        if rev is None:
            raise NotFoundError("Revision not found")
        return await self.save(entry_id, rev.title, rev.summary, rev.body, entry.version, actor_id)

    async def delete(self, entry_id: int) -> None:
        await self._session.delete(await self._get(entry_id))
        await self._session.flush()

    # ----- public -------------------------------------------------------------

    async def published(self, kind: str) -> list[dict]:
        rows = await self._session.execute(
            select(
                ContentEntry.slug, ContentEntry.published_at, ContentRevision.title, ContentRevision.summary,
                # Changelog entries are short and shown in full on one page.
                *([ContentRevision.body] if kind == "changelog" else []),
            )
            .join(ContentRevision, (ContentRevision.entry_id == ContentEntry.id)
                  & (ContentRevision.version == ContentEntry.published_version))
            .where(ContentEntry.kind == kind)
            .order_by(ContentEntry.published_at.desc())
            .limit(200)
        )
        return [dict(r._mapping) for r in rows]

    async def published_one(self, kind: str, slug: str) -> dict:
        row = (await self._session.execute(
            select(ContentEntry.slug, ContentEntry.published_at, ContentRevision.title, ContentRevision.summary,
                   ContentRevision.body, ContentRevision.version)
            .join(ContentRevision, (ContentRevision.entry_id == ContentEntry.id)
                  & (ContentRevision.version == ContentEntry.published_version))
            .where(ContentEntry.kind == kind, ContentEntry.slug == slug)
        )).first()
        if row is None:
            raise NotFoundError("Page not found")
        return dict(row._mapping)
