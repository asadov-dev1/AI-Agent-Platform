"""Chunks of project files (the project knowledge base).

Every search takes exactly one ``project_id`` and filters on it: there is
no query here that can return chunks of more than one project. Callers
establish the caller's access to that project first.
"""
from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.files.models import FileStatus, ProjectFile, ProjectFileChunk
from app.domain.workspaces.models import Project, ProjectMember, Workspace
from app.repositories.org_scope import org_visible


class ProjectKnowledgeRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def visible_role(self, project_id: int, user_id: int) -> str | None:
        """The caller's role in the project, if they are a member and the
        project's organization (if any) still admits them; else None."""
        result = await self._session.execute(
            select(ProjectMember.role)
            .join(Project, Project.id == ProjectMember.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def replace_chunks(self, file_id: int, project_id: int, rows: list[dict]) -> None:
        await self._session.execute(
            delete(ProjectFileChunk).where(ProjectFileChunk.file_id == file_id)
        )
        for index, row in enumerate(rows):
            self._session.add(
                ProjectFileChunk(file_id=file_id, project_id=project_id, chunk_index=index, **row)
            )
        await self._session.execute(
            update(ProjectFile)
            .where(ProjectFile.id == file_id)
            .values(
                chunk_count=len(rows),
                embedded_chunks=sum(1 for r in rows if r.get("embedding") is not None),
            )
        )
        await self._session.flush()

    async def clear_chunks(self, file_id: int) -> None:
        await self._session.execute(
            delete(ProjectFileChunk).where(ProjectFileChunk.file_id == file_id)
        )
        await self._session.execute(
            update(ProjectFile).where(ProjectFile.id == file_id)
            .values(chunk_count=0, embedded_chunks=0)
        )

    def _ready_in_project(self, project_id: int):
        # Only chunks of files that are ready in this very project: a file
        # being reprocessed or failed is never served from stale chunks.
        return and_(
            ProjectFileChunk.project_id == project_id,
            ProjectFile.project_id == project_id,
            ProjectFile.status == FileStatus.ready.value,
        )

    async def search_text(
        self, project_id: int, query: str, limit: int
    ) -> list[tuple[ProjectFileChunk, str, float]]:
        tsq = func.websearch_to_tsquery("simple", query)
        rank = func.ts_rank(ProjectFileChunk.search_tsv, tsq)
        result = await self._session.execute(
            select(ProjectFileChunk, ProjectFile.filename, rank.label("rank"))
            .join(ProjectFile, ProjectFile.id == ProjectFileChunk.file_id)
            .where(self._ready_in_project(project_id), ProjectFileChunk.search_tsv.op("@@")(tsq))
            .order_by(rank.desc(), ProjectFileChunk.id)
            .limit(limit)
        )
        return [(c, name, float(r)) for c, name, r in result.all()]

    async def search_vector(
        self, project_id: int, embedding: list[float], limit: int, max_distance: float
    ) -> list[tuple[ProjectFileChunk, str, float]]:
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        distance = ProjectFileChunk.embedding.cosine_distance(embedding)
        result = await self._session.execute(
            select(ProjectFileChunk, ProjectFile.filename, distance.label("distance"))
            .join(ProjectFile, ProjectFile.id == ProjectFileChunk.file_id)
            .where(self._ready_in_project(project_id), ProjectFileChunk.embedding.is_not(None))
            .order_by(distance)
            .limit(limit)
        )
        return [
            (c, name, float(d)) for c, name, d in result.all()
            if d is not None and d <= max_distance
        ]
