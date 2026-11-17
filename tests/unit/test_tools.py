import pytest

from app.tools.base import ToolExecutionError
from app.tools.calculator_tool import CalculatorTool
from app.tools.datetime_tool import CurrentDateTimeTool
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry



async def test_calculator_evaluates_basic_arithmetic():
    result = await CalculatorTool().execute({"expression": "12 * (3 + 4)"})
    assert result == "84"


async def test_calculator_rejects_non_arithmetic_input():
    """Proves the calculator does NOT use eval()/exec() -- arbitrary
    code (even something as simple as a name lookup or a call) must
    be rejected, not executed."""
    with pytest.raises(ToolExecutionError):
        await CalculatorTool().execute({"expression": "__import__('os').system('echo hi')"})


async def test_calculator_rejects_missing_expression():
    with pytest.raises(ToolExecutionError):
        await CalculatorTool().execute({})


async def test_calculator_handles_division_by_zero():
    with pytest.raises(ToolExecutionError):
        await CalculatorTool().execute({"expression": "1 / 0"})


async def test_datetime_tool_returns_iso_utc_timestamp():
    result = await CurrentDateTimeTool().execute({})
    assert "T" in result
    assert result.endswith("+00:00")


def test_registry_exposes_exactly_the_builtin_tools():
    registry = ToolRegistry()
    ids = {tool.id for tool in registry.list_tools()}
    assert ids == {
        "calculator", "current_datetime", "project_file_search", "project_file_read",
        "media_ask", "memory_search", "memory_save", "knowledge_query", "http_fetch", "web_search", "web_read", "browser", "integration_list", "integration_call", "integration_run_tool",
        "code_search", "code_trace", "code_dependencies", "code_list_dir", "code_read_file", "code_grep",
        "code_write_file", "code_edit_file", "code_git_status", "code_run",
    }


def test_registry_produces_valid_openai_function_schema():
    registry = ToolRegistry()
    schemas = registry.to_openai_function_schemas()
    assert len(schemas) == 25
    for schema in schemas:
        assert schema["type"] == "function"
        assert "name" in schema["function"]
        assert "parameters" in schema["function"]


async def test_executor_runs_a_known_tool_successfully():
    executor = ToolExecutor(ToolRegistry())
    result = await executor.execute("calculator", {"expression": "2 + 2"})
    assert result.success is True
    assert result.output == "4"


async def test_executor_rejects_unknown_tool_id():
    executor = ToolExecutor(ToolRegistry())
    result = await executor.execute("not_a_real_tool", {})
    assert result.success is False
    assert "Unknown tool" in result.output


async def test_executor_never_raises_on_bad_tool_arguments():
    """The executor must always return a ToolExecutionResult, even
    when the tool itself fails -- never let an exception propagate up
    into the agent's response loop."""
    executor = ToolExecutor(ToolRegistry())
    result = await executor.execute("calculator", {"expression": "not an expression"})
    assert result.success is False
    assert isinstance(result.output, str)


async def test_executor_times_out_a_slow_tool():
    import asyncio

    from app.tools.base import Tool, ToolRiskLevel

    class SlowTool(Tool):
        id = "slow_tool"
        description = "deliberately slow, for testing the timeout"
        risk_level = ToolRiskLevel.low
        input_schema = {"type": "object", "properties": {}}

        async def execute(self, arguments):
            await asyncio.sleep(30)
            return "should never get here"

    class SingleToolRegistry(ToolRegistry):
        def get(self, tool_id):
            return SlowTool() if tool_id == "slow_tool" else None

    executor = ToolExecutor(SingleToolRegistry())
    result = await executor.execute("slow_tool", {})
    assert result.success is False
    assert "timed out" in result.output.lower()
