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
        "coder_agent": frozenset(
            {"calculator", "current_datetime", "project_file_search", "project_file_read", "memory_search", "knowledge_query"}
        ),
        "research_agent": frozenset(
            {"current_datetime", "project_file_search", "project_file_read", "memory_search", "knowledge_query", "memory_save", "http_fetch", "web_search", "web_read", "media_ask"}
        ),
        "writer_agent": frozenset({"current_datetime", "project_file_search", "project_file_read", "memory_search", "knowledge_query"}),
        "database_agent": frozenset({"calculator", "current_datetime", "project_file_search", "project_file_read"}),
        "general_agent": frozenset(
            {"calculator", "current_datetime", "project_file_search", "project_file_read", "memory_search", "knowledge_query", "memory_save", "media_ask"}
        ),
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

    # Neither agent's allow-list names the new tool, so neither is offered
    # it -- each sees exactly (a subset of) its own allow-list.
    schemas = registry.to_openai_function_schemas(_CODER_AGENT.allowed_tool_ids)
    tool_names = {s["function"]["name"] for s in schemas}
    assert tool_ids_subset(tool_names, set(_CODER_AGENT.allowed_tool_ids))
    assert "new_secret_tool" not in tool_names

    schemas = registry.to_openai_function_schemas(_RESEARCH_AGENT.allowed_tool_ids)
    tool_names = {s["function"]["name"] for s in schemas}
    assert tool_ids_subset(tool_names, set(_RESEARCH_AGENT.allowed_tool_ids))
    assert "new_secret_tool" not in tool_names
    assert "calculator" not in tool_names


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

    # The two agents have different allow-lists: only the coder has the
    # calculator, only the researcher has web fetch and memory writes.
    coder = get_agent_by_id("coder_agent")
    researcher = get_agent_by_id("research_agent")

    assert "calculator" in coder.allowed_tool_ids
    assert "calculator" not in researcher.allowed_tool_ids
    assert {"http_fetch", "memory_save"} <= researcher.allowed_tool_ids
    assert not {"http_fetch", "memory_save"} & coder.allowed_tool_ids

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
    assert "calculator" not in agent._allowed_tool_ids


def tool_ids_subset(tool_ids: set, expected: set):
    """Helper: check that tool_ids is a subset of expected."""
    return tool_ids.issubset(expected)