from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.files.models import FileStatus, MessageAttachment, ProjectFile
from app.domain.workspaces.models import Project, ProjectMember, Workspace
from app.repositories.org_scope import org_visible


class FileRepository:
    """Every read is scoped through project membership: a file is only
    ever returned to a user who is a member of its project."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> ProjectFile:
        file = ProjectFile(**fields)
        self._session.add(file)
        await self._session.flush()
        return file

    async def get_by_upload_key(self, user_id: int, upload_key: str) -> ProjectFile | None:
        result = await self._session.execute(
            select(ProjectFile)
            .where(ProjectFile.user_id == user_id, ProjectFile.upload_key == upload_key)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_id(self, file_id: int) -> ProjectFile | None:
        result = await self._session.execute(
            select(ProjectFile)
            .where(ProjectFile.id == file_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_accessible(self, file_id: int, user_id: int) -> tuple[ProjectFile, str] | None:
        """(file, caller's project role) if the caller is a member of the
        file's project, else None."""
        result = await self._session.execute(
            select(ProjectFile, ProjectMember.role)
            .join(ProjectMember, ProjectMember.project_id == ProjectFile.project_id)
            .join(Project, Project.id == ProjectFile.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                ProjectFile.id == file_id, ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        row = result.one_or_none()
        return None if row is None else (row[0], row[1])

    async def list_accessible_by_ids(self, file_ids: list[int], user_id: int) -> list[ProjectFile]:
        if not file_ids:
            return []
        result = await self._session.execute(
            select(ProjectFile)
            .join(ProjectMember, ProjectMember.project_id == ProjectFile.project_id)
            .join(Project, Project.id == ProjectFile.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                ProjectFile.id.in_(file_ids), ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return list(result.scalars().all())

    async def list_for_project(
        self, project_id: int, before_id: int | None, limit: int
    ) -> list[ProjectFile]:
        statement = select(ProjectFile).where(ProjectFile.project_id == project_id)
        if before_id is not None:
            statement = statement.where(ProjectFile.id < before_id)
        result = await self._session.execute(
            statement.order_by(ProjectFile.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def count_for_project(self, project_id: int) -> int:
        result = await self._session.execute(
            select(func.count(ProjectFile.id)).where(ProjectFile.project_id == project_id)
        )
        return int(result.scalar_one())

    async def search_text(
        self, project_ids: list[int], query: str, limit: int
    ) -> list[ProjectFile]:
        """Ready files in the given projects whose name or extracted text
        contains ``query`` (case-insensitive substring; wildcards in the
        query are matched literally)."""
        if not project_ids:
            return []
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        result = await self._session.execute(
            select(ProjectFile)
            .where(
                ProjectFile.project_id.in_(project_ids),
                ProjectFile.status == FileStatus.ready.value,
                ProjectFile.filename.ilike(pattern, escape="\\")
                | ProjectFile.extracted_text.ilike(pattern, escape="\\"),
            )
            .order_by(ProjectFile.id.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def set_status(
        self,
        file_id: int,
        status: str,
        *,
        expected: tuple[str, ...],
        extracted_text: str | None = None,
        error: str | None = None,
        processed: bool = False,
    ) -> bool:
        values: dict = {"status": status, "error": error}
        if extracted_text is not None:
            values["extracted_text"] = extracted_text
        if processed:
            values["processed_at"] = func.now()
        result = await self._session.execute(
            update(ProjectFile)
            .where(ProjectFile.id == file_id, ProjectFile.status.in_(expected))
            .values(**values)
        )
        return result.rowcount == 1

    async def delete(self, file_id: int) -> None:
        await self._session.execute(delete(ProjectFile).where(ProjectFile.id == file_id))

    # --- message attachments -------------------------------------------

    async def attach(self, message_id: int, file_ids: list[int]) -> None:
        for file_id in file_ids:
            self._session.add(MessageAttachment(message_id=message_id, file_id=file_id))
        await self._session.flush()

    async def list_attached(self, message_ids: list[int]) -> dict[int, list[ProjectFile]]:
        """message_id -> its attached files (only files that still exist)."""
        if not message_ids:
            return {}
        result = await self._session.execute(
            select(MessageAttachment.message_id, ProjectFile)
            .join(ProjectFile, ProjectFile.id == MessageAttachment.file_id)
            .where(MessageAttachment.message_id.in_(message_ids))
            .order_by(MessageAttachment.message_id, ProjectFile.id)
        )
        attached: dict[int, list[ProjectFile]] = {}
        for message_id, file in result.all():
            attached.setdefault(message_id, []).append(file)
        return attached
