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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    ValidationAppError,
)
from app.core.logging import get_logger
from app.domain.files.models import FileStatus, ProjectFile
from app.domain.workspaces.models import ProjectRole
from app.repositories.file_repository import FileRepository
from app.repositories.job_repository import JobRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.services.audit_service import AuditService
from app.repositories.media_repository import MediaRepository
from app.services.file_inspection import inspect_upload, is_text_extractable, media_kind
from app.services.file_storage import FileStorage, FileStorageError, get_file_storage

logger = get_logger(__name__)

FILE_PROCESS_JOB = "file_process"
MEDIA_PROCESS_JOB = "media_process"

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
        upload_key: str | None = None,
    ) -> ProjectFile:
        """``upload_key`` makes the upload idempotent per user: a retry with
        the same key (e.g. after a lost response) returns the file the first
        attempt created instead of storing a duplicate."""
        role = await self._project_role(project_id, user_id)
        if role not in _UPLOAD_ROLES:
            raise AuthorizationError("Your role in this project cannot upload files")
        if upload_key is not None:
            replay = await self._replayed_upload(user_id, upload_key, project_id, data)
            if replay is not None:
                return replay
        if len(data) > max(self._settings.max_upload_bytes, self._settings.media_max_upload_bytes):
            raise PayloadTooLargeError("File exceeds the upload limit")
        from app.services.usage_meter_service import UsageMeterService

        await UsageMeterService(self._session).ensure_available(user_id, "storage_bytes", extra=len(data))
        await UsageMeterService(self._session).ensure_project_org_available(project_id, "storage_bytes", extra=len(data))
        inspected = inspect_upload(raw_filename, data)
        kind = media_kind(inspected.content_type)
        media_prefs = None
        if kind is not None:
            limit = (
                self._settings.max_upload_bytes if kind == "image"
                else self._settings.media_max_upload_bytes
            )
            if len(data) > limit:
                raise PayloadTooLargeError(f"{kind.capitalize()} files are limited to {limit} bytes")
            media_prefs = await self._check_media_allowed(kind, user_id)
        elif len(data) > self._settings.max_upload_bytes:
            raise PayloadTooLargeError(
                f"File exceeds the {self._settings.max_upload_bytes} byte limit"
            )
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

        # Media is analysed (and may be skipped by the user's privacy
        # setting) by the media job; everything else by the text job.
        analyse_media = kind is not None and media_prefs is not None and media_prefs[0]
        needs_processing = analyse_media or (
            kind is None and is_text_extractable(inspected.content_type)
        )
        try:
            file = await self._files.add(
                project_id=project_id,
                user_id=user_id,
                filename=inspected.filename,
                content_type=inspected.content_type,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                storage_key=key,
                upload_key=upload_key,
                status=(
                    FileStatus.uploaded.value if needs_processing else FileStatus.ready.value
                ),
            )
            if kind is not None and media_prefs is not None and media_prefs[1]:
                await MediaRepository(self._session).add_asset(
                    file_id=file.id, user_id=user_id, kind=kind,
                    status="pending" if analyse_media else "skipped",
                )
            if needs_processing:
                await JobRepository(self._session).enqueue(
                    MEDIA_PROCESS_JOB if kind is not None else FILE_PROCESS_JOB,
                    {"file_id": file.id}, user_id,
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
        except BaseException as exc:
            # The row did not commit, so the blob would be an orphan.
            await self._session.rollback()
            try:
                await self._storage.delete(key)
            except FileStorageError:
                logger.error("file_storage_orphan_blob", extra={"storage_key": key})
            if upload_key is not None and isinstance(exc, IntegrityError):
                # A concurrent retry with the same key committed first.
                replay = await self._replayed_upload(user_id, upload_key, project_id, data)
                if replay is not None:
                    return replay
            raise
        return file

    async def _replayed_upload(
        self, user_id: int, upload_key: str, project_id: int, data: bytes
    ) -> ProjectFile | None:
        existing = await self._files.get_by_upload_key(user_id, upload_key)
        if existing is None:
            return None
        if existing.project_id != project_id or existing.sha256 != hashlib.sha256(data).hexdigest():
            raise ConflictError("Idempotency key was already used for a different upload")
        return existing

    async def _check_media_allowed(self, kind: str, user_id: int) -> tuple[bool, bool]:
        """(analyse now?, track as a media asset?) for an upload of ``kind``.

        Audio and video need a configured provider (rejected up front
        rather than left stuck); an image is stored as before when vision
        is not configured. The user's privacy setting turns analysis off
        without blocking the upload. The daily limit applies to every
        tracked media file."""
        s = self._settings
        if kind == "audio" and not s.stt_enabled:
            raise ValidationAppError("Audio uploads need speech-to-text, which is not configured")
        if kind == "video" and not (s.stt_enabled or s.vision_enabled):
            raise ValidationAppError(
                "Video uploads need speech-to-text or vision, neither is configured"
            )
        if kind == "image" and not s.vision_enabled:
            return (False, False)
        from app.services.media_service import MediaService

        await MediaService(self._session, s).enforce_daily_limit(user_id)
        prefs = await MediaRepository(self._session).get_preferences(user_id)
        return (prefs.allow_external_processing, True)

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
