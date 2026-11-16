"""Project file management: upload, list, download, delete.

Authorization is by project role, enforced here (never by the client):

    read / download ... any project member (owner, admin, member, viewer)
    upload ............ owner, admin, member
    delete ............ owner, admin, or the member who uploaded the file

A file the caller cannot access is reported as 404, not 403, so file ids
of other projects cannot be probed.
"""
import hashlib

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
)
from app.core.logging import get_logger
from app.domain.files.models import FileStatus, ProjectFile
from app.domain.workspaces.models import ProjectRole
from app.repositories.file_repository import FileRepository
from app.repositories.job_repository import JobRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.services.audit_service import AuditService
from app.services.file_inspection import inspect_upload, is_text_extractable
from app.services.file_storage import FileStorage, FileStorageError, get_file_storage

logger = get_logger(__name__)

FILE_PROCESS_JOB = "file_process"

_UPLOAD_ROLES = {ProjectRole.owner.value, ProjectRole.admin.value, ProjectRole.member.value}
_MANAGE_ROLES = {ProjectRole.owner.value, ProjectRole.admin.value}


class FileService:
    def __init__(
        self,
        session: AsyncSession,
        storage: FileStorage | None = None,
        settings: Settings | None = None,
    ):
        self._session = session
        self._settings = settings or get_settings()
        self._storage = storage or get_file_storage(self._settings)
        self._files = FileRepository(session)
        self._members = ProjectMemberRepository(session)

    async def _project_role(self, project_id: int, user_id: int) -> str:
        member = await self._members.get(project_id, user_id)
        if member is None:
            raise NotFoundError("Project not found")
        return member.role

    async def upload(
        self,
        project_id: int,
        user_id: int,
        raw_filename: str | None,
        data: bytes,
        request: Request | None = None,
    ) -> ProjectFile:
        role = await self._project_role(project_id, user_id)
        if role not in _UPLOAD_ROLES:
            raise AuthorizationError("Your role in this project cannot upload files")
        if len(data) > self._settings.max_upload_bytes:
            raise PayloadTooLargeError(
                f"File exceeds the {self._settings.max_upload_bytes} byte limit"
            )
        inspected = inspect_upload(raw_filename, data)
        if await self._files.count_for_project(project_id) >= self._settings.max_files_per_project:
            raise ConflictError(
                f"This project already has the maximum of "
                f"{self._settings.max_files_per_project} files"
            )

        key = self._storage.new_key()
        try:
            await self._storage.write(key, data)
        except FileStorageError:
            logger.error("file_storage_write_failed", exc_info=True)
            raise

        needs_processing = is_text_extractable(inspected.content_type)
        try:
            file = await self._files.add(
                project_id=project_id,
                user_id=user_id,
                filename=inspected.filename,
                content_type=inspected.content_type,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                storage_key=key,
                status=(
                    FileStatus.uploaded.value if needs_processing else FileStatus.ready.value
                ),
            )
            if needs_processing:
                await JobRepository(self._session).enqueue(
                    FILE_PROCESS_JOB, {"file_id": file.id}, user_id
                )
            await AuditService(self._session).record(
                "file.upload",
                actor_user_id=user_id,
                resource_type="file",
                resource_id=file.id,
                details={
                    "project_id": project_id,
                    "content_type": inspected.content_type,
                    "size_bytes": len(data),
                },
                request=request,
            )
            await self._session.commit()
        except BaseException:
            # The row did not commit, so the blob would be an orphan.
            await self._session.rollback()
            try:
                await self._storage.delete(key)
            except FileStorageError:
                logger.error("file_storage_orphan_blob", extra={"storage_key": key})
            raise
        return file

    async def list_files(
        self, project_id: int, user_id: int, before_id: int | None, limit: int
    ) -> list[ProjectFile]:
        await self._project_role(project_id, user_id)
        return await self._files.list_for_project(project_id, before_id, limit)

    async def get_file(self, file_id: int, user_id: int) -> ProjectFile:
        found = await self._files.get_accessible(file_id, user_id)
        if found is None:
            raise NotFoundError("File not found")
        return found[0]

    async def read_content(self, file_id: int, user_id: int) -> tuple[ProjectFile, bytes]:
        file = await self.get_file(file_id, user_id)
        try:
            return file, await self._storage.read(file.storage_key)
        except FileStorageError as exc:
            logger.error("file_storage_read_failed", extra={"file_id": file_id})
            raise NotFoundError("File content is not available") from exc

    async def delete(self, file_id: int, user_id: int, request: Request | None = None) -> None:
        found = await self._files.get_accessible(file_id, user_id)
        if found is None:
            raise NotFoundError("File not found")
        file, role = found
        may_delete = role in _MANAGE_ROLES or (
            role == ProjectRole.member.value and file.user_id == user_id
        )
        if not may_delete:
            raise AuthorizationError("Your role in this project cannot delete this file")

        key = file.storage_key
        await self._files.delete(file.id)
        await AuditService(self._session).record(
            "file.delete",
            actor_user_id=user_id,
            resource_type="file",
            resource_id=file.id,
            details={"project_id": file.project_id},
            request=request,
        )
        await self._session.commit()
        # The row is gone first: a crash here leaves an unreferenced blob
        # (wasted space, logged), never a row pointing at missing bytes.
        try:
            await self._storage.delete(key)
        except FileStorageError:
            logger.error("file_storage_orphan_blob", extra={"storage_key": key})
