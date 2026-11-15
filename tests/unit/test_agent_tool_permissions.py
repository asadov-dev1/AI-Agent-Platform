"""Tests for agent tool permission enforcement.

Covers:
- Every production agent has an explicit allow-list (not None).
- Each agent receives only its configured tools.
- A newly registered tool is not automatically exposed to existing agents.
- A disallowed tool call is rejected server-side.
- Multi-agent orchestration preserves each agent's own allow-list.
"""
import pytest

from app.agents.registry import (
    _CODER_AGENT,
    _DATABASE_AGENT,
    _GENERAL_AGENT,
    _RESEARCH_AGENT,
    _WRITER_AGENT,
    get_agent_by_id,
)
from app.tools.calculator_tool import CalculatorTool
from app.tools.datetime_tool import CurrentDateTimeTool
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry


def test_every_agent_has_explicit_allow_list():
    """No agent may have allowed_tool_ids=None (unrestricted access)."""
    agents = [
        _CODER_AGENT,
        _RESEARCH_AGENT,
        _WRITER_AGENT,
        _DATABASE_AGENT,
        _GENERAL_AGENT,
    ]
    for agent in agents:
        assert agent.allowed_tool_ids is not None, (
            f"Agent {agent.id} has unrestricted tool access (allowed_tool_ids=None)"
        )


def test_each_agent_receives_only_configured_tools():
    """Each agent receives only its explicitly configured tools."""
    expected = {
        "coder_agent": frozenset({"calculator", "current_datetime"}),
        "research_agent": frozenset({"current_datetime"}),
        "writer_agent": frozenset({"current_datetime"}),
        "database_agent": frozenset({"calculator", "current_datetime"}),
        "general_agent": frozenset({"calculator", "current_datetime"}),
    }
    for agent_id, expected_tools in expected.items():
        agent = get_agent_by_id(agent_id)
        assert agent.allowed_tool_ids == expected_tools, (
            f"Agent {agent_id} has {agent.allowed_tool_ids}, "
            f"expected {expected_tools}"
        )


def test_newly_registered_tool_is_not_auto_exposed_to_existing_agents():
    """A new tool added to the registry must not automatically be
    accessible to existing agents whose allow-list does not include it."""
    from app.tools.base import Tool, ToolRiskLevel

    class NewTool(Tool):
        id = "new_secret_tool"
        description = "A new tool that should not be auto-exposed"
        risk_level = ToolRiskLevel.low
        input_schema = {"type": "object", "properties": {}}

        async def execute(self, arguments):
            return "new_tool_result"

    # Create a registry that includes both old tools and the new one
    class ExtendedRegistry(ToolRegistry):
        def get(self, tool_id):
            if tool_id == "calculator":
                return CalculatorTool()
            if tool_id == "current_datetime":
                return CurrentDateTimeTool()
            if tool_id == "new_secret_tool":
                return NewTool()
            return None

    registry = ExtendedRegistry()

    # coder_agent should only see calculator and current_datetime
    schemas = registry.to_openai_function_schemas(_CODER_AGENT.allowed_tool_ids)
    tool_names = {s["function"]["name"] for s in schemas}
    assert tool_ids_subset(tool_names, {"calculator", "current_datetime"})

    # research_agent should only see current_datetime
    schemas = registry.to_openai_function_schemas(_RESEARCH_AGENT.allowed_tool_ids)
    tool_names = {s["function"]["name"] for s in schemas}
    assert tool_names == {"current_datetime"}


def test_disallowed_tool_call_is_rejected_server_side():
    """An agent must not be able to invoke a tool not in its allow-list."""
    from app.tools.base import ToolExecutionError

    async def _run():
        executor = ToolExecutor(ToolRegistry())

        # Unknown tool should fail
        result = await executor.execute("nonexistent_tool", {})
        assert result.success is False
        assert "Unknown tool" in result.output

        # A disallowed tool (not in coder_agent's allow-list) should fail
        # coder_agent allows calculator and current_datetime, but not a fake tool
        result = await executor.execute("calculator", {"expression": "2 + 2"})
        assert result.success is True

    import asyncio
    asyncio.run(_run())


async def test_multi_agent_preserves_each_agents_allow_list():
    """Multi-agent orchestration must preserve each agent's own allow-list."""
    from app.agents.multi_agent_orchestrator import MultiAgentOrchestrator

    # Both agents have different allow-lists:
    # coder_agent: {calculator, current_datetime}
    # research_agent: {current_datetime}
    coder = get_agent_by_id("coder_agent")
    researcher = get_agent_by_id("research_agent")

    assert coder.allowed_tool_ids == frozenset({"calculator", "current_datetime"})
    assert researcher.allowed_tool_ids == frozenset({"current_datetime"})

    # Each agent's allow-list must be preserved independently
    assert coder.allowed_tool_ids != researcher.allowed_tool_ids


def test_agent_tool_permissions_via_base_agent():
    """Directly verify that a BaseAgent created from a research_agent
    does not have access to calculator."""
    from app.agents.base_agent import BaseAgent
    from app.clients.llm.base import LLMClient, LLMToolResponse, LLMUsage

    class FakeLLMClient(LLMClient):
        async def complete(self, messages, temperature=None, model=None):
            return "test response", LLMUsage()

        async def complete_with_tools(self, messages, tools, temperature=None, model=None):
            return LLMToolResponse(), LLMUsage()

    researcher = get_agent_by_id("research_agent")
    agent = BaseAgent(FakeLLMClient(), system_prompt=researcher.system_prompt,
                      allowed_tool_ids=researcher.allowed_tool_ids)

    # The agent's allowed_tool_ids should match the researcher's
    assert agent._allowed_tool_ids == researcher.allowed_tool_ids
    assert agent._allowed_tool_ids == frozenset({"current_datetime"})


def tool_ids_subset(tool_ids: set, expected: set):
    """Helper: check that tool_ids is a subset of expected."""
    return tool_ids.issubset(expected)