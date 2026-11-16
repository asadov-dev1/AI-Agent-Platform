"""Code projects: connect a repository to a platform project, clone it
into an isolated workspace, keep it in sync and indexed.

Clone, sync and index are background jobs (job types ``code_clone`` and
``code_index``, handlers in app/workers/job_handlers/code_jobs.py); the API
only validates, records intent and enqueues, in one transaction.
"""
import asyncio
from pathlib import Path

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.code import providers
from app.code.git import GitError, validate_remote_url
from app.code.workspace import Layout, remove_tree
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.code.models import CodeProject
from app.domain.workspaces.models import ProjectRole
from app.repositories.code_repository import CodeRepository
from app.repositories.job_repository import JobRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.schemas.code import CodeProjectCreate
from app.services.audit_service import AuditService
from app.services.code_connection_service import CodeConnectionService

CODE_CLONE_JOB = "code_clone"
CODE_INDEX_JOB = "code_index"
_WRITE_ROLES = {ProjectRole.owner.value, ProjectRole.admin.value, ProjectRole.member.value}


class CodeProjectService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = CodeRepository(session)
        self._layout = Layout(self._settings)

    async def create(self, user_id: int, payload: CodeProjectCreate, request: Request | None = None) -> CodeProject:
        member = await ProjectMemberRepository(self._session).get(payload.project_id, user_id)
        if member is None:
            raise NotFoundError("Project not found")
        if member.role not in _WRITE_ROLES:
            raise ValidationAppError("You need write access to the project to connect a repository")
        try:
            ref = validate_remote_url(payload.repo_url, frozenset(self._settings.code_hosts))
        except GitError as exc:
            raise ValidationAppError(str(exc)) from exc
        if await self._repo.count_projects(user_id) >= self._settings.code_max_projects_per_user:
            raise ConflictError("Code project limit reached; delete one first")
        if await self._repo.find_project(user_id, ref.host, ref.path) is not None:
            raise ConflictError("This repository is already connected")

        connections = CodeConnectionService(self._session, self._settings)
        connection = None
        default_branch, can_push = payload.branch or "main", False
        if payload.connection_id is not None:
            connection = await connections.get(payload.connection_id, user_id)
            if connection.host != ref.host:
                raise ValidationAppError("The connection belongs to a different git host")
            try:
                info = await providers.get_repository(
                    self._settings, ref.host, await connections.use_token(connection), ref.path
                )
            except providers.ProviderError as exc:
                raise ConflictError(str(exc)) from exc
            default_branch, can_push = payload.branch or info.default_branch, info.can_push

        project = await self._repo.add_project(
            owner_id=user_id, project_id=payload.project_id, connection_id=connection.id if connection else None,
            name=payload.name or ref.path.rsplit("/", 1)[-1], host=ref.host, repo_path=ref.path,
            default_branch=default_branch, can_push=can_push, status="cloning",
        )
        await JobRepository(self._session).enqueue(CODE_CLONE_JOB, {"code_project_id": project.id}, user_id)
        await AuditService(self._session).record(
            "code.project.create", actor_user_id=user_id, resource_type="code_project", resource_id=project.id,
            details={"repo": f"{ref.host}/{ref.path}", "authenticated": connection is not None}, request=request,
        )
        return project

    async def get(self, code_project_id: int, user_id: int) -> CodeProject:
        project = await self._repo.get_project(code_project_id, user_id)
        if project is None:
            raise NotFoundError("Code project not found")
        return project

    async def reindex(self, code_project_id: int, user_id: int) -> CodeProject:
        project = await self.get(code_project_id, user_id)
        if project.status != "ready":
            raise ConflictError("The repository is not cloned yet")
        if project.index_status == "indexing":
            raise ConflictError("Indexing is already running")
        project.index_status, project.index_error = "indexing", None
        await JobRepository(self._session).enqueue(CODE_INDEX_JOB, {"code_project_id": project.id}, user_id)
        return project

    async def sync(self, code_project_id: int, user_id: int, request: Request | None = None) -> CodeProject:
        """Fetches the latest default branch into the main checkout (open
        tasks keep their own worktrees and base commits) and re-indexes."""
        project = await self.get(code_project_id, user_id)
        if project.status != "ready":
            raise ConflictError("The repository is not cloned yet")
        if project.index_status == "indexing":
            raise ConflictError("A sync or index is already running")
        project.index_status, project.index_error = "indexing", None
        await JobRepository(self._session).enqueue(
            CODE_CLONE_JOB, {"code_project_id": project.id, "sync": True}, user_id
        )
        await AuditService(self._session).record(
            "code.project.sync", actor_user_id=user_id, resource_type="code_project", resource_id=project.id,
            details={}, request=request,
        )
        return project

    async def delete(self, code_project_id: int, user_id: int, request: Request | None = None) -> Path:
        """Deletes the rows; returns the workspace directory, which the caller
        removes with ``remove_workspace`` only after the transaction commits."""
        project = await self.get(code_project_id, user_id)
        if await self._repo.live_task_count_for_project(project.id):
            raise ConflictError("Discard or publish the open coding tasks first")
        directory = self._layout.project_dir(project.id)
        await self._repo.delete(project)
        await AuditService(self._session).record(
            "code.project.delete", actor_user_id=user_id, resource_type="code_project", resource_id=code_project_id,
            details={"repo": f"{project.host}/{project.repo_path}"}, request=request,
        )
        return directory

    async def remove_workspace(self, directory: Path) -> None:
        if directory.exists():
            await asyncio.to_thread(remove_tree, directory, self._layout.root)
