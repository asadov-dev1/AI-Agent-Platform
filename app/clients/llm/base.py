"""The interface every LLM provider client implements.

Agents and services depend on this Protocol, never on a concrete
provider SDK. Adding a new provider means writing one new class here
and wiring it in composition -- nothing else in the codebase changes.
"""
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict


class ChatMessage(TypedDict):
    role: str
    content: str


@dataclass
class ToolCall:
    id: str
    tool_id: str
    arguments: dict[str, Any]


@dataclass
class LLMUsage:
    """Token usage from an LLM provider call.

    All counts are in tokens as reported by the provider.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass
class LLMToolResponse:
    """Result of a tool-enabled completion call.

    Exactly one of (content, tool_calls) is meaningful: if the model
    decided to call tools, tool_calls is non-empty and content is
    typically empty (the caller must execute the tools and make a
    follow-up call); otherwise content holds the final text answer.
    """

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)


class TextStream(Protocol):
    """Receives the text of ONE streaming completion as it is generated.

    The provider client calls ``begin()`` once the provider has accepted a
    streaming request, ``delta(text)`` for every fragment of generated
    answer text, in order, and ``end()`` after the stream finished
    successfully. On failure ``end()`` is not called: the segment is
    abandoned, and whatever the caller does next (a fallback model, a
    retry, a tool round) starts a new segment with ``begin()``.

    Only answer text is delivered. Tool-call fragments are assembled by
    the client and returned in the normal LLMToolResponse; they are never
    passed here. An exception raised by a TextStream method propagates
    out of the call unchanged (it is not a provider failure).
    """

    async def begin(self) -> None: ...

    async def delta(self, text: str) -> None: ...

    async def end(self) -> None: ...


class LLMClient(Protocol):
    async def complete(
        self,
        messages: list[ChatMessage],
        temperature: float | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, LLMUsage]:
        """Returns the assistant's reply text and token usage.

        max_tokens: hard cap on generated output tokens for this call
        (None = provider default). Used by callers that expect a small
        machine-readable verdict (TaskAnalyzer), so a verbose model
        cannot turn a tiny classification into a long, slow generation.

        temperature: overrides the provider's default sampling
        temperature for this call (see prior note -- TaskAnalyzer
        needs 0.0, BaseAgent wants the provider default).

        model: overrides the client's configured default model for
        this call. Needed for the Adaptive Model Router (Master Spec
        Sec. 17-19): the router picks a model per-request based on
        TaskAnalysis.complexity, so the choice must be a per-call
        parameter, not fixed at client construction time.

        Implementations must raise ProviderTimeoutError / ProviderError
        (from clients.llm.exceptions) on failure -- never a raw SDK
        exception or bare network error. Every call must be bounded by
        a total wall-clock deadline (ProviderTimeoutError on expiry),
        not only by per-socket-operation timeouts.
        """
        ...

    async def complete_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
        temperature: float | None = None,
        model: str | None = None,
    ) -> tuple[LLMToolResponse, LLMUsage]:
        """Like complete(), but offers the model a set of callable
        tools (OpenAI-compatible function-calling schema -- see
        ToolRegistry.to_openai_function_schemas()). Used by the
        Dynamic Tool System (Master Spec Sec. 25-27).

        A separate method rather than overloading complete()'s return
        type: complete() is used in many places that only ever want a
        plain string back (Task Analyzer, plain conversational
        replies without tool access) -- changing its contract would
        ripple through every caller for a capability most of them
        don't need.

        Streaming (both methods): a client whose class sets
        ``supports_streaming = True`` also accepts an ``on_text:
        TextStream | None`` keyword argument. Given one, the client makes
        a genuinely incremental provider request and reports the answer
        text through it as it arrives; the return value is identical to
        the non-streaming call (assembled text / tool calls, usage).
        Clients without that attribute are called without ``on_text``:
        the defined fallback is a single non-streaming request, whose
        text the caller receives only in the return value.
        """
        ...
