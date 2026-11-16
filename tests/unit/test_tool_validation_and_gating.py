"""Tool argument validation, context binding and the approval gate."""
import pytest

from app.tools.base import Tool, ToolContext, ToolRiskLevel
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry, register_tool
from app.tools.validation import validate_arguments

SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 2, "maxLength": 5},
        "count": {"type": "integer", "minimum": 1, "maximum": 3},
        "mode": {"type": "string", "enum": ["a", "b"]},
        "flag": {"type": "boolean"},
    },
    "required": ["query"],
    "additionalProperties": False,
}


@pytest.mark.parametrize(
    "arguments, problem",
    [
        ({"query": "ok"}, None),
        ({"query": "ok", "count": 3, "mode": "b", "flag": True}, None),
        ("not a dict", "must be a JSON object"),
        ({}, "missing required argument 'query'"),
        ({"query": "ok", "extra": 1}, "unknown argument 'extra'"),
        ({"query": 5}, "must be of type string"),
        ({"query": "x"}, "shorter than 2"),
        ({"query": "toolong"}, "longer than 5"),
        ({"query": "ok", "count": 0}, ">= 1"),
        ({"query": "ok", "count": 4}, "<= 3"),
        ({"query": "ok", "count": True}, "must be of type integer"),  # bool is not an int here
        ({"query": "ok", "count": 1.5}, "must be of type integer"),
        ({"query": "ok", "mode": "c"}, "must be one of"),
        ({"query": "ok", "flag": "yes"}, "must be of type boolean"),
    ],
)
def test_validate_arguments(arguments, problem):
    result = validate_arguments(SCHEMA, arguments)
    assert (result is None) if problem is None else (problem in result)


class _Registry(ToolRegistry):
    def __init__(self, tool):
        self._tool = tool

    def get(self, tool_id):
        return self._tool if tool_id == self._tool.id else None


class EchoTool(Tool):
    id = "echo"
    description = "echo"
    risk_level = ToolRiskLevel.low
    input_schema = {
        "type": "object",
        "properties": {"text": {"type": "string", "maxLength": 10}},
        "required": ["text"],
        "additionalProperties": False,
    }

    def __init__(self):
        self.calls = []

    async def execute(self, arguments, *args):
        self.calls.append((arguments, args))
        return f"echo:{arguments['text']}"


async def test_invalid_arguments_never_reach_the_tool():
    tool = EchoTool()
    executor = ToolExecutor(_Registry(tool))
    for bad in ({}, {"text": "x" * 11}, {"text": "ok", "rm": "-rf"}, {"text": 1}):
        result = await executor.execute("echo", bad)
        assert result.success is False and result.output.startswith("Invalid arguments")
    assert tool.calls == []
    assert (await executor.execute("echo", {"text": "hi"})).output == "echo:hi"


async def test_context_bound_tool_requires_and_receives_the_context():
    tool = EchoTool()
    tool.needs_context = True
    assert (await ToolExecutor(_Registry(tool)).execute("echo", {"text": "hi"})).success is False
    assert tool.calls == []

    context = ToolContext(user_id=7, project_id=3)
    result = await ToolExecutor(_Registry(tool), context=context).execute("echo", {"text": "hi"})
    assert result.success is True
    assert tool.calls == [({"text": "hi"}, (context,))]


async def test_approval_gated_tool_is_denied_without_a_gate():
    tool = EchoTool()
    tool.requires_approval = True
    result = await ToolExecutor(_Registry(tool)).execute("echo", {"text": "hi"})
    assert result.success is False and "approval" in result.output
    assert tool.calls == []


async def test_approval_gate_decides_whether_the_tool_runs():
    tool = EchoTool()
    tool.requires_approval = True
    asked = []

    async def reject(t, arguments):
        asked.append((t.id, arguments))
        return False, "rejected"

    async def approve(t, arguments):
        asked.append((t.id, arguments))
        return True, "approved"

    denied = await ToolExecutor(_Registry(tool), approval_gate=reject).execute("echo", {"text": "hi"})
    assert denied.success is False and "did not approve" in denied.output and tool.calls == []

    allowed = await ToolExecutor(_Registry(tool), approval_gate=approve).execute("echo", {"text": "hi"})
    assert allowed.success is True and len(tool.calls) == 1
    assert asked == [("echo", {"text": "hi"})] * 2


async def test_gate_is_not_consulted_for_invalid_arguments():
    tool = EchoTool()
    tool.requires_approval = True

    async def gate(t, arguments):  # pragma: no cover - must not run
        raise AssertionError("a human must never be asked to approve an invalid call")

    result = await ToolExecutor(_Registry(tool), approval_gate=gate).execute("echo", {})
    assert result.success is False


def test_builtin_tool_risk_and_approval_flags():
    tools = {t.id: t for t in ToolRegistry().list_tools()}
    assert tools["http_fetch"].requires_approval and tools["http_fetch"].risk_level == ToolRiskLevel.high
    assert tools["memory_save"].risk_level == ToolRiskLevel.medium
    for tool_id in ("project_file_search", "project_file_read", "memory_search", "memory_save"):
        assert tools[tool_id].needs_context
    # Every published schema is closed: unknown arguments are rejected.
    for tool_id, tool in tools.items():
        if tool.needs_context or tool.requires_approval:
            assert tool.input_schema.get("additionalProperties") is False, tool_id


def test_register_tool_rejects_duplicates():
    with pytest.raises(ValueError):
        register_tool(EchoTool.__new__(type("Dup", (EchoTool,), {"id": "calculator"})))
