from app.tools.base import Tool
from app.tools.calculator_tool import CalculatorTool
from app.tools.datetime_tool import CurrentDateTimeTool

_TOOLS: dict[str, Tool] = {}


def register_tool(tool: Tool) -> None:
    """Adds a tool to the platform catalog. This is the extension point:
    a new tool is one Tool subclass plus one register_tool() call (and an
    explicit grant in each agent that should be allowed to use it --
    registration alone gives no agent access)."""
    if not tool.id or tool.id in _TOOLS:
        raise ValueError(f"tool id {tool.id!r} is empty or already registered")
    _TOOLS[tool.id] = tool


def _register_builtin_tools() -> None:
    # Imported here: these tools use services that import the registry's
    # consumers, and a module-level import would be circular.
    from app.tools.browser_tool import BrowserTool
    from app.tools.http_fetch_tool import HttpFetchTool
    from app.tools.integration_tools import IntegrationCallTool, IntegrationListTool, IntegrationRunToolTool
    from app.tools.media_tools import MediaAskTool
    from app.tools.memory_tools import KnowledgeQueryTool, MemorySaveTool, MemorySearchTool
    from app.tools.project_file_tools import ProjectFileReadTool, ProjectFileSearchTool
    from app.tools.code_tools import (
        CodeDependenciesTool, CodeEditFileTool, CodeGitStatusTool, CodeGrepTool, CodeListDirTool,
        CodeReadFileTool, CodeRunTool, CodeSearchTool, CodeTraceTool, CodeWriteFileTool,
    )
    from app.tools.web_search_tool import WebReadTool, WebSearchTool

    for tool in (
        CalculatorTool(),
        CurrentDateTimeTool(),
        ProjectFileSearchTool(),
        ProjectFileReadTool(),
        MediaAskTool(),
        MemorySearchTool(),
        MemorySaveTool(),
        KnowledgeQueryTool(),
        HttpFetchTool(),
        WebSearchTool(),
        WebReadTool(),
        BrowserTool(),
        IntegrationListTool(),
        IntegrationCallTool(),
        IntegrationRunToolTool(),
        CodeSearchTool(),
        CodeTraceTool(),
        CodeDependenciesTool(),
        CodeListDirTool(),
        CodeReadFileTool(),
        CodeGrepTool(),
        CodeWriteFileTool(),
        CodeEditFileTool(),
        CodeGitStatusTool(),
        CodeRunTool(),
    ):
        register_tool(tool)


_register_builtin_tools()


def known_tool_ids() -> frozenset[str]:
    return frozenset(_TOOLS)


class ToolRegistry:
    """Central catalog of available tools (Master Spec Sec. 26).

    An explicit registry, populated through register_tool() -- not a
    mechanism that scans the filesystem for tool classes: every tool
    that can run on the platform is named in code that was reviewed.
    """

    def list_tools(self) -> list[Tool]:
        return list(_TOOLS.values())

    def get(self, tool_id: str) -> Tool | None:
        return _TOOLS.get(tool_id)

    def to_openai_function_schemas(self, allowed_tool_ids: frozenset[str] | None = None) -> list[dict]:
        """OpenAI-compatible function-calling schema list, for passing
        to LLMClient.complete_with_tools().

        allowed_tool_ids: when given, only schemas for those tool ids
        are included -- this is the first enforcement point of the
        Agent Permission System (Sec. 40): a restricted agent is never
        even OFFERED a disallowed tool, not just blocked from using
        one after requesting it.
        """
        tools = self.list_tools()
        if allowed_tool_ids is not None:
            tools = [t for t in tools if t.id in allowed_tool_ids]
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.id,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                },
            }
            for tool in tools
        ]
