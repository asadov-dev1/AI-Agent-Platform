import pytest

from app.agents.base_agent import BaseAgent
from app.agents.registry import get_agent_by_id
from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.tools.registry import ToolRegistry



def test_research_agent_has_its_explicit_allow_list_without_calculator():
    research_agent = get_agent_by_id("research_agent")
    assert research_agent.allowed_tool_ids == frozenset({
        "current_datetime", "project_file_search", "project_file_read",
        "memory_search", "knowledge_query", "memory_save", "http_fetch",
        "web_search", "web_read", "media_ask",
    })
    assert "calculator" not in research_agent.allowed_tool_ids


def test_coder_agent_has_its_explicit_allow_list_without_web_or_memory_writes():
    coder_agent = get_agent_by_id("coder_agent")
    assert coder_agent.allowed_tool_ids == frozenset({
        "calculator", "current_datetime", "project_file_search", "project_file_read",
        "memory_search", "knowledge_query",
    })
    assert not {"http_fetch", "memory_save"} & coder_agent.allowed_tool_ids


class CapturingSchemasClient:
    """Captures exactly which tool schemas were offered, then returns
    a plain text response (no tool call requested)."""

    def __init__(self):
        self.offered_tool_names: list[str] = []

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.offered_tool_names = [t["function"]["name"] for t in tools]
        return LLMToolResponse(content="done"), LLMUsage()


async def test_restricted_agent_is_never_offered_the_calculator_tool():
    client = CapturingSchemasClient()
    research_def = get_agent_by_id("research_agent")
    agent = BaseAgent(
        client, system_prompt=research_def.system_prompt, allowed_tool_ids=research_def.allowed_tool_ids
    )

    await agent.respond_with_tools([{"role": "user", "content": "what's 2+2?"}], ToolRegistry())

    assert "calculator" not in client.offered_tool_names
    assert "current_datetime" in client.offered_tool_names


async def test_unrestricted_agent_is_offered_all_tools():
    client = CapturingSchemasClient()
    agent = BaseAgent(client, system_prompt="x", allowed_tool_ids=None)

    await agent.respond_with_tools([{"role": "user", "content": "hi"}], ToolRegistry())

    assert set(client.offered_tool_names) == {
        "calculator", "current_datetime", "project_file_search", "project_file_read",
        "memory_search", "knowledge_query", "memory_save", "media_ask", "http_fetch", "web_search", "web_read", "browser", "integration_list", "integration_call", "integration_run_tool",
        "code_search", "code_trace", "code_dependencies", "code_list_dir", "code_read_file", "code_grep",
        "code_write_file", "code_edit_file", "code_git_status", "code_run",
    }


class ForbiddenToolRequestingClient:
    """Simulates a misbehaving/adversarial model response that requests
    a tool it was never offered -- the defense-in-depth case."""

    def __init__(self):
        self.call_count = 0

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.call_count += 1
        if self.call_count == 1:
            return LLMToolResponse(
                tool_calls=[ToolCall(id="x", tool_id="calculator", arguments={"expression": "2+2"})]
            ), LLMUsage()
        return LLMToolResponse(content="fine, I won't use the calculator"), LLMUsage()


async def test_disallowed_tool_call_is_rejected_server_side_even_if_requested():
    """Defense-in-depth: even if a restricted agent's underlying model
    somehow requests a disallowed tool anyway, the tool must NOT
    actually execute -- permission is enforced by the platform, not
    trusted to model behavior."""
    client = ForbiddenToolRequestingClient()
    research_def = get_agent_by_id("research_agent")
    agent = BaseAgent(
        client, system_prompt=research_def.system_prompt, allowed_tool_ids=research_def.allowed_tool_ids
    )

    result, _usage = await agent.respond_with_tools(
        [{"role": "user", "content": "calculate something"}], ToolRegistry()
    )

    assert result == "fine, I won't use the calculator"
    assert client.call_count == 2  # rejected, then asked again without executing calculator
