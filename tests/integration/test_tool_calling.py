import pytest

from app.agents.base_agent import BaseAgent
from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class ScriptedToolCallingClient:
    """Simulates a real provider's tool-calling round-trip: first call
    returns a tool_call, second call (after the tool result is fed
    back) returns the final text answer. This is what a real
    OpenAI-compatible provider does; scripting it here avoids needing
    a real API key while still exercising the exact same code path
    BaseAgent.respond_with_tools drives."""

    def __init__(self):
        self.call_count = 0
        self.last_messages = None

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.call_count += 1
        self.last_messages = messages

        if self.call_count == 1:
            return LLMToolResponse(
                tool_calls=[
                    ToolCall(id="call_1", tool_id="calculator", arguments={"expression": "7 * 6"})
                ]
            ), LLMUsage()
        return LLMToolResponse(content="7 times 6 is 42."), LLMUsage()

    async def complete(self, messages, temperature=None, model=None):
        return "fallback, should not be used in this test", LLMUsage()


async def test_agent_executes_a_real_tool_call_and_returns_final_answer():
    client = ScriptedToolCallingClient()
    agent = BaseAgent(client, system_prompt="test agent")

    reply, _usage = await agent.respond_with_tools(
        [{"role": "user", "content": "what is 7 times 6?"}], ToolRegistry()
    )

    assert reply == "7 times 6 is 42."
    assert client.call_count == 2

    # The second call's message history must include the tool's ACTUAL
    # computed result ("42"), proving the real CalculatorTool ran --
    # not a stubbed/fake value.
    tool_messages = [m for m in client.last_messages if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["content"] == "42"


class AlwaysCallsToolClient:
    """Never returns a final answer -- always requests the same tool
    call again, to prove the iteration bound actually stops the loop."""

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        return LLMToolResponse(
            tool_calls=[ToolCall(id="x", tool_id="calculator", arguments={"expression": "1+1"})]
        ), LLMUsage()

    async def complete(self, messages, temperature=None, model=None):
        return "forced final answer after hitting the iteration limit", LLMUsage()


async def test_tool_iteration_limit_prevents_uncontrolled_loop():
    client = AlwaysCallsToolClient()
    agent = BaseAgent(client, system_prompt="test agent")

    reply, _usage = await agent.respond_with_tools(
        [{"role": "user", "content": "loop forever"}], ToolRegistry()
    )

    # Must terminate with SOME answer, not hang or raise, despite the
    # model never voluntarily stopping requesting tool calls.
    assert reply == "forced final answer after hitting the iteration limit"


async def test_tool_call_arguments_are_replayed_to_the_provider_as_json():
    """Regression: the assistant tool-call turn sent back to the provider
    must carry ``function.arguments`` as a JSON-encoded string (the
    OpenAI-compatible wire contract). It used to be ``str(dict)`` -- a
    Python repr with single quotes -- which providers reject or
    misread, failing every execution whose tool call had arguments."""
    import json

    client = ScriptedToolCallingClient()
    agent = BaseAgent(client, system_prompt="test agent")

    await agent.respond_with_tools(
        [{"role": "user", "content": "what is 7 times 6?"}], ToolRegistry()
    )

    assistant_turns = [m for m in client.last_messages if m.get("tool_calls")]
    assert len(assistant_turns) == 1
    function = assistant_turns[0]["tool_calls"][0]["function"]
    assert function["name"] == "calculator"
    assert isinstance(function["arguments"], str)
    assert json.loads(function["arguments"]) == {"expression": "7 * 6"}
