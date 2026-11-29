import json

from app.agents.registry import DEFAULT_AGENT
from app.clients.llm.base import ChatMessage, LLMClient, LLMUsage
from app.core.logging import get_logger
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)

# Master Spec Sec. 23: "Set execution limits... recursion/depth
# limits" -- bounds how many tool-call round-trips one response can
# take before forcing a final answer. Prevents an uncontrolled
# tool-call loop from a misbehaving/adversarial model response.
_MAX_TOOL_ITERATIONS = 3
# Bounds the tool calls ONE model turn may request. Calls beyond it are
# answered "not executed" (every tool_call_id still gets a result, as the
# provider contract requires) instead of fanning out without limit.
_MAX_TOOL_CALLS_PER_ROUND = 8


def tool_result_message(tool_id: str, output: str, succeeded: bool) -> str:
    """What the model sees for one tool call. A failure is labelled as one,
    so it can never be mistaken for the tool's data and the model can tell
    the user what did not work and continue without it."""
    if succeeded:
        return output
    return f"[tool '{tool_id}' failed -- tell the user if it matters, and continue without it]\n{output}"


class BaseAgent:
    """Depends only on the LLMClient Protocol -- never a concrete provider."""

    def __init__(
        self,
        llm_client: LLMClient,
        system_prompt: str | None = None,
        allowed_tool_ids: frozenset[str] | None = None,
        tool_context=None,
        approval_gate=None,
        reply_stream=None,
    ):
        self._llm_client = llm_client
        self._system_prompt = system_prompt or DEFAULT_AGENT.system_prompt
        # None = unrestricted (Sec. 40 Agent Permission System).
        self._allowed_tool_ids = allowed_tool_ids
        # Who the tools act for (app.tools.base.ToolContext) and how a
        # human approves approval-gated tools. Both optional: without a
        # context, context-bound tools refuse to run; without a gate,
        # approval-gated tools are denied.
        self._tool_context = tool_context
        self._approval_gate = approval_gate
        # Optional TextStream (app/clients/llm/base.py) that receives this
        # agent's answer text while it is generated. Every LLM round of
        # respond()/respond_with_tools() is its own segment: a round that
        # ends in tool calls is superseded by the next round. Only this
        # agent's own completions are streamed; reviewers, planners and
        # mergers that share the LLM client never receive it.
        self._reply_stream = reply_stream

    def _stream_kwargs(self) -> dict:
        # A client without streaming support is called exactly as before
        # (the non-streaming fallback): the reply then arrives whole.
        if self._reply_stream is None or not getattr(
            self._llm_client, "supports_streaming", False
        ):
            return {}
        return {"on_text": self._reply_stream}

    async def respond(
        self, history: list[ChatMessage], model: str | None = None
    ) -> tuple[str, LLMUsage]:
        """Plain completion without tools. Returns (reply_text, usage),
        the same shape as LLMClient.complete()."""
        messages: list[ChatMessage] = [
            {"role": "system", "content": self._system_prompt},
            *history,
        ]
        return await self._llm_client.complete(messages, model=model, **self._stream_kwargs())

    async def respond_with_tools(
        self,
        history: list[ChatMessage],
        tool_registry: ToolRegistry,
        model: str | None = None,
        on_tool_call=None,
    ) -> tuple[str, LLMUsage]:
        """Like respond(), but offers the registry's tools to the model
        and executes any tool calls it requests, bounded to
        _MAX_TOOL_ITERATIONS round-trips (Master Spec Sec. 23, 26).

        Enforces this agent's tool permissions (Sec. 40) at TWO
        points: (1) restricted tools are never included in the
        schemas offered to the model, and (2) even if a tool call for
        a disallowed tool comes back anyway (a misbehaving/adversarial
        response, since nothing guarantees the model only calls what
        it was offered), it is rejected server-side rather than
        executed -- "never rely only on model instructions" applied
        literally.

        on_tool_call: optional callback invoked as
        on_tool_call(tool_id, arguments, result_or_error, succeeded)
        for every tool invocation -- used by the worker to persist
        per-tool execution events to the SSE stream. If the callback
        also has an async ``started(tool_id, arguments)`` method, it is
        awaited immediately before a permitted tool runs, so progress
        can show a tool as in flight (see
        app.workers.execution_progress.ToolCallRecorder). A plain
        callable without it works exactly as before.

        Returns a tuple of (reply_text, usage) where usage contains
        the aggregated token usage from all LLM calls made during
        this execution.
        """
        executor = ToolExecutor(
            tool_registry, context=self._tool_context, approval_gate=self._approval_gate
        )
        tool_schemas = tool_registry.to_openai_function_schemas(self._allowed_tool_ids)
        on_tool_start = getattr(on_tool_call, "started", None)

        messages: list[ChatMessage] = [
            {"role": "system", "content": self._system_prompt},
            *history,
        ]

        total_usage = LLMUsage()

        for _ in range(_MAX_TOOL_ITERATIONS):
            response, usage = await self._llm_client.complete_with_tools(
                messages, tools=tool_schemas, model=model, **self._stream_kwargs()
            )
            total_usage.input_tokens += usage.input_tokens
            total_usage.output_tokens += usage.output_tokens
            total_usage.total_tokens += usage.total_tokens

            if not response.tool_calls:
                return response.content, total_usage

            # Model requested tool(s) -- execute each, append the
            # assistant's tool-call turn plus the tool results, then
            # loop for a follow-up completion.
            messages.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.tool_id,
                            # The wire contract is a JSON-encoded
                            # string. str(dict) is a Python repr
                            # (single quotes), which providers reject
                            # or misread on the follow-up call.
                            "arguments": json.dumps(call.arguments),
                        },
                    }
                    for call in response.tool_calls
                ],
            })

            for position, call in enumerate(response.tool_calls):
                if position >= _MAX_TOOL_CALLS_PER_ROUND:
                    logger.warning("agent_tool_call_over_round_limit", extra={"tool_id": call.tool_id})
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": tool_result_message(
                            call.tool_id,
                            f"Not executed: at most {_MAX_TOOL_CALLS_PER_ROUND} tool calls per step.",
                            False,
                        ),
                    })
                    if on_tool_call is not None:
                        await on_tool_call(call.tool_id, call.arguments, None, False)
                    continue
                if self._allowed_tool_ids is not None and call.tool_id not in self._allowed_tool_ids:
                    logger.warning(
                        "agent_tool_call_denied_by_permission",
                        extra={"tool_id": call.tool_id},
                    )
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": f"Permission denied: this agent is not permitted to use '{call.tool_id}'.",
                    })
                    if on_tool_call is not None:
                        await on_tool_call(call.tool_id, call.arguments, None, False)
                    continue

                if on_tool_start is not None:
                    await on_tool_start(call.tool_id, call.arguments)
                result = await executor.execute(call.tool_id, call.arguments)
                logger.info(
                    "agent_tool_call",
                    extra={"tool_id": call.tool_id, "success": result.success},
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": tool_result_message(call.tool_id, result.output, result.success),
                })
                if on_tool_call is not None:
                    await on_tool_call(call.tool_id, call.arguments, result.output, result.success)

        # Exceeded the iteration bound without a final answer -- force
        # one last tools-disabled call so the user still gets a reply
        # rather than an uncontrolled loop or a hard failure.
        final, usage = await self._llm_client.complete(
            messages, model=model, **self._stream_kwargs()
        )
        total_usage.input_tokens += usage.input_tokens
        total_usage.output_tokens += usage.output_tokens
        total_usage.total_tokens += usage.total_tokens
        return final, total_usage
