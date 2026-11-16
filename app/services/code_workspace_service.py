"""File access for code projects (main checkout, read-only) and coding
tasks (worktrees, writable while the task is open). Used by both the API
and the agents' tools, so the same path, secret-file and size rules apply
to a person and to a model."""
import asyncio
import re
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.code import workspace as ws
from app.code.paths import UnsafePathError, language_of, normalize_relative
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.code.models import CodeProject, CodeTask

EDITABLE_STATUSES = ("draft", "running", "ready", "failed")


class CodeWorkspaceService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self.layout = ws.Layout(self._settings)

    # --- locations -----------------------------------------------------------
    def repo_path(self, project: CodeProject) -> Path:
        return self.layout.repo_dir(project.id)

    def task_path(self, project: CodeProject, task: CodeTask) -> Path:
        return self.layout.task_dir(project.id, task.id)

    def _existing(self, path: Path) -> Path:
        if not path.is_dir():
            raise ConflictError("The workspace is not available (it may still be cloning)")
        return path

    @staticmethod
    def _wrap(exc: Exception) -> Exception:
        if isinstance(exc, FileNotFoundError):
            return NotFoundError("No such file or directory")
        return ValidationAppError(str(exc) or "Invalid path")

    # --- reads ---------------------------------------------------------------
    async def list_dir(self, base: Path, rel: str = "") -> list[dict]:
        try:
            return await asyncio.to_thread(ws.list_dir, self._existing(base), rel)
        except (UnsafePathError, FileNotFoundError, ws.WorkspaceError) as exc:
            raise self._wrap(exc) from exc

    async def read(self, base: Path, rel: str) -> tuple[str, int]:
        try:
            return await asyncio.to_thread(ws.read_text, self._existing(base), rel, self._settings.code_max_file_bytes)
        except (UnsafePathError, FileNotFoundError, ws.WorkspaceError) as exc:
            raise self._wrap(exc) from exc

    async def grep(self, base: Path, text: str, subdir: str = "", max_matches: int = 40) -> list[tuple[str, int, str]]:
        """Case-insensitive LITERAL search. The text is never interpreted as a
        regular expression: a model- or user-supplied pattern must not be able
        to stall a worker with catastrophic backtracking."""
        if not text or len(text) > 200:
            raise ValidationAppError("The search text must be 1-200 characters")
        compiled = re.compile(re.escape(text), re.IGNORECASE)
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(ws.grep, self._existing(base), compiled, max_matches, self._settings.code_max_file_bytes, subdir),
                timeout=15,
            )
        except asyncio.TimeoutError as exc:
            raise ValidationAppError("The search took too long; narrow the text or path") from exc
        except (UnsafePathError, FileNotFoundError, ws.WorkspaceError) as exc:
            raise self._wrap(exc) from exc

    @staticmethod
    def language(path: str) -> str | None:
        return language_of(path)

    # --- writes (task worktrees only) ---------------------------------------------
    def _editable(self, task: CodeTask) -> None:
        if task.status not in EDITABLE_STATUSES:
            raise ConflictError("This task is closed; its files can no longer be changed")

    @staticmethod
    def invalidate_approval(task: CodeTask) -> None:
        task.approved_commit, task.approved_at, task.approved_acknowledged = None, None, []

    async def write(self, project: CodeProject, task: CodeTask, rel: str, content: str) -> int:
        self._editable(task)
        try:
            size = await asyncio.to_thread(
                ws.write_text, self._existing(self.task_path(project, task)), rel, content,
                self._settings.code_max_file_bytes,
            )
        except (UnsafePathError, FileNotFoundError, ws.WorkspaceError) as exc:
            raise self._wrap(exc) from exc
        self.invalidate_approval(task)
        return size

    async def edit(self, project: CodeProject, task: CodeTask, rel: str, old: str, new: str) -> None:
        """Replaces exactly one occurrence of ``old`` -- an ambiguous or
        missing match is an error, never a guess."""
        if not old:
            raise ValidationAppError("old_text must not be empty")
        text, _ = await self.read(self.task_path(project, task), rel)
        count = text.count(old)
        if count == 0:
            raise ValidationAppError("old_text was not found in the file")
        if count > 1:
            raise ValidationAppError(f"old_text matches {count} places; include more surrounding lines to make it unique")
        await self.write(project, task, rel, text.replace(old, new, 1))

    async def delete(self, project: CodeProject, task: CodeTask, rel: str) -> None:
        self._editable(task)
        try:
            await asyncio.to_thread(ws.delete_file, self._existing(self.task_path(project, task)), normalize_relative(rel))
        except (UnsafePathError, FileNotFoundError, ws.WorkspaceError) as exc:
            raise self._wrap(exc) from exc
        self.invalidate_approval(task)

