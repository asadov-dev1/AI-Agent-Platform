from app.tools.base import Tool
from app.tools.calculator_tool import CalculatorTool
from app.tools.datetime_tool import CurrentDateTimeTool

_TOOLS: dict[str, Tool] = {
    tool.id: tool
    for tool in (CalculatorTool(), CurrentDateTimeTool())
}


class ToolRegistry:
    """Central catalog of available tools (Master Spec Sec. 26).

    Deliberately a thin, explicit registry -- not a plugin-discovery
    mechanism scanning the filesystem for tool classes. There are two
    tools; a discovery mechanism would be speculative infrastructure
    for a catalog this small (Sec. 27's "build the underlying
    extensibility first" is satisfied by this class existing as the
    seam a future discovery mechanism would populate, not by building
    that mechanism now with nothing to discover).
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
