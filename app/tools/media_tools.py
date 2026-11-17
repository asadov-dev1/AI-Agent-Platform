"""Multimodal analysis of a project file (image, audio, video) for agents.

Reuses MediaService.ask -- the same path as POST /api/v1/media/{id}/ask --
so the user's external-processing consent, file access check and analyzer
configuration all apply unchanged. Scoped like project_file_read: the file
must belong to the project named by the ToolContext and the context's user
must still be a member. The model supplies only a file id and a question.
"""
from typing import Any

from app.core.exceptions import AppError
from app.database.session import new_worker_session_context
from app.repositories.file_repository import FileRepository
from app.tools.base import Tool, ToolContext, ToolExecutionError, ToolRiskLevel
from app.tools.project_file_tools import UNTRUSTED_NOTE, _require_project


class MediaAskTool(Tool):
    id = "media_ask"
    description = (
        "Answers a question about an image, audio or video file in the current project, by file_id "
        "(as returned by project_file_search). For video, timestamp_seconds selects a frame."
    )
    risk_level = ToolRiskLevel.low
    needs_context = True
    # Provider-backed vision/audio analysis is far slower than a text lookup.
    execution_timeout = 90.0
    input_schema = {
        "type": "object",
        "properties": {
            "file_id": {"type": "integer", "minimum": 1, "maximum": 2_147_483_647},
            "question": {"type": "string", "minLength": 2, "maxLength": 1000},
            "timestamp_seconds": {"type": "number", "minimum": 0, "maximum": 86_400},
        },
        "required": ["file_id", "question"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        # Imported here: media_service imports services that import the registry.
        from app.services.media_service import MediaService

        context: ToolContext = args[0]
        question = arguments["question"].strip()
        if len(question) < 2:
            raise ToolExecutionError("The question is too short.")
        async with new_worker_session_context() as session:
            project_id = await _require_project(session, context)
            file = await FileRepository(session).get_by_id(arguments["file_id"])
            # A file of another project is reported exactly like a missing one.
            if file is None or file.project_id != project_id:
                raise ToolExecutionError("No such file in this project.")
            try:
                answer = await MediaService(session).ask(
                    file.id, context.user_id, question, arguments.get("timestamp_seconds")
                )
            except AppError as exc:
                raise ToolExecutionError(exc.message) from exc
            filename = file.filename
        return f"{UNTRUSTED_NOTE}\nAnalysis of {filename!r}:\n{answer}"
