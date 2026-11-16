"""Tools over the user's long-term memory (app/services/memory_service.py).

Both act strictly for the ToolContext's user. ``memory_save`` is medium
risk: it writes durable state that will be recalled into future
conversations, so what it stores is bounded and source-tagged ``agent``
(the user can review and delete it in the Memory page).
"""
from typing import Any

from app.core.exceptions import AppError
from app.database.session import new_worker_session_context
from app.services.memory_service import MemoryService
from app.tools.base import Tool, ToolContext, ToolExecutionError, ToolRiskLevel


class MemorySearchTool(Tool):
    id = "memory_search"
    description = (
        "Searches the user's long-term memory (facts, preferences and notes saved "
        "in earlier conversations) for information relevant to a query."
    )
    risk_level = ToolRiskLevel.low
    needs_context = True
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 2, "maxLength": 500},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        context: ToolContext = args[0]
        async with new_worker_session_context() as session:
            hits = await MemoryService(session).search(
                context.user_id, arguments["query"], project_id=context.project_id, limit=5
            )
            await session.commit()
        if not hits:
            return "No relevant memory found."
        return "\n".join(f"- [{hit.memory.kind}] {hit.memory.content}" for hit in hits)


class MemorySaveTool(Tool):
    id = "memory_save"
    description = (
        "Saves one durable fact or preference about the user to long-term memory so "
        "it is available in future conversations. Use only for information the user "
        "stated and would want remembered; never for secrets or passwords."
    )
    risk_level = ToolRiskLevel.medium
    needs_context = True
    input_schema = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "minLength": 3, "maxLength": 1000},
            "kind": {"type": "string", "enum": ["fact", "preference", "note"]},
        },
        "required": ["content"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        context: ToolContext = args[0]
        async with new_worker_session_context() as session:
            try:
                _memory, created = await MemoryService(session).save(
                    context.user_id,
                    arguments["content"],
                    kind=arguments.get("kind", "fact"),
                    source="agent",
                    project_id=context.project_id,
                )
            except AppError as exc:
                raise ToolExecutionError(exc.message) from exc
            await session.commit()
        return "Saved to long-term memory." if created else "This was already in long-term memory."
