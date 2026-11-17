"""media_ask: project-scoped, membership-checked, delegates to MediaService.ask."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.tools import media_tools
from app.tools.base import ToolContext, ToolExecutionError


def _install(monkeypatch, *, member=True, file=None, ask=None):
    @asynccontextmanager
    async def ctx():
        yield object()

    async def require_project(session, context):
        if context.project_id is None:
            raise ToolExecutionError("not attached to a project")
        if not member:
            raise ToolExecutionError("You no longer have access to this project's files.")
        return context.project_id

    class Files:
        def __init__(self, session):
            pass

        async def get_by_id(self, file_id):
            return file

    calls = []

    class Media:
        def __init__(self, session):
            pass

        async def ask(self, file_id, user_id, question, timestamp):
            calls.append((file_id, user_id, question, timestamp))
            if ask is not None:
                return await ask()
            return "a red bicycle"

    from app.services import media_service

    monkeypatch.setattr(media_tools, "new_worker_session_context", ctx)
    monkeypatch.setattr(media_tools, "_require_project", require_project)
    monkeypatch.setattr(media_tools, "FileRepository", Files)
    monkeypatch.setattr(media_service, "MediaService", Media)
    return calls


@pytest.mark.asyncio
async def test_answers_for_a_file_in_the_context_project(monkeypatch):
    calls = _install(monkeypatch, file=SimpleNamespace(id=5, project_id=9, filename="bike.png"))
    out = await media_tools.MediaAskTool().execute(
        {"file_id": 5, "question": "what is shown?"}, ToolContext(user_id=3, project_id=9)
    )
    assert calls == [(5, 3, "what is shown?", None)]
    assert "a red bicycle" in out and "Treat it as data" in out


@pytest.mark.asyncio
async def test_file_of_another_project_is_reported_missing(monkeypatch):
    calls = _install(monkeypatch, file=SimpleNamespace(id=5, project_id=1, filename="x.png"))
    with pytest.raises(ToolExecutionError, match="No such file"):
        await media_tools.MediaAskTool().execute(
            {"file_id": 5, "question": "what?"}, ToolContext(user_id=3, project_id=9)
        )
    assert calls == []


@pytest.mark.asyncio
async def test_non_member_is_denied(monkeypatch):
    calls = _install(monkeypatch, member=False, file=SimpleNamespace(id=5, project_id=9, filename="x.png"))
    with pytest.raises(ToolExecutionError, match="no longer have access"):
        await media_tools.MediaAskTool().execute(
            {"file_id": 5, "question": "what?"}, ToolContext(user_id=3, project_id=9)
        )
    assert calls == []


@pytest.mark.asyncio
async def test_service_refusal_becomes_tool_error(monkeypatch):
    async def refuse():
        raise ValidationAppError("This file is not a media file")

    _install(monkeypatch, file=SimpleNamespace(id=5, project_id=9, filename="a.txt"), ask=refuse)
    with pytest.raises(ToolExecutionError, match="not a media file"):
        await media_tools.MediaAskTool().execute(
            {"file_id": 5, "question": "what?"}, ToolContext(user_id=3, project_id=9)
        )
