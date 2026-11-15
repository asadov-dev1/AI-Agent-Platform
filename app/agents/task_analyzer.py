import json

from app.clients.llm.base import LLMClient
from app.clients.llm.exceptions import ProviderError
from app.core.exceptions import AppError
from app.schemas.task_analysis import TaskAnalysisResult

_ANALYSIS_PROMPT = """You are a task analysis engine. Given a user's request, output ONLY a compact JSON object (no prose, no explanation, no markdown fences) with exactly these fields. Be brief: at most 4 agents, at most 5 tools, at most 6 steps of at most 12 words each.

{{
  "task_category": "coding" | "research" | "writing" | "database" | "general",
  "complexity": "low" | "medium" | "high",
  "required_agents": [list of recommended agent role names as strings],
  "required_tools": [list of recommended tool names as strings],
  "estimated_risk_level": "low" | "medium" | "high",
  "suggested_execution_steps": [ordered list of short strings describing sub-steps]
}}

User request:
{task}
"""


_DEFAULT_MAX_TOKENS = 400
# Generous upper bound on characters per output token, used only to
# reject a response far larger than the requested max_tokens allows.
_MAX_CHARS_PER_TOKEN = 8


class TaskAnalysisError(AppError):
    """Raised when the task cannot be analyzed (parse failure or provider error).

    Deliberately no silent fallback to a default TaskAnalysisResult --
    future routing decisions (Agent Selection, Model Router) will
    depend on this data, so a misleading default is worse than an
    explicit, typed failure the caller must handle.
    """

    status_code = 502
    error_code = "task_analysis_failed"


class TaskAnalyzer:
    """User Task -> Structured Task Analysis.

    Deliberately does NOT select a final agent or model (Master Spec
    Sec. 20). Downstream components (not yet built: Intelligent Agent
    Selection, Adaptive Model Router) will consume this output.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        model: str | None = None,
        max_tokens: int = _DEFAULT_MAX_TOKENS,
    ):
        """model: None = the client's default model.

        max_tokens: hard cap requested from the provider for the verdict.
        Also bounds what is accepted back (see _max_response_chars): a
        provider that ignores the cap must not get an oversized verdict
        parsed and persisted.
        """
        self._client = llm_client
        self._model = model
        self._max_tokens = max_tokens
        self._max_response_chars = max_tokens * _MAX_CHARS_PER_TOKEN

    async def analyze(self, task: str) -> TaskAnalysisResult:
        messages = [
            {"role": "user", "content": _ANALYSIS_PROMPT.format(task=task)}
        ]

        try:
            # LLMClient.complete() returns (text, usage). The analyzer's
            # own token usage is not yet attributed to a message (the
            # analysis runs before the pending reply exists); it is
            # unpacked here so the contract is honoured, not discarded
            # silently inside a string operation.
            raw, _usage = await self._client.complete(
                messages,
                temperature=0.0,
                model=self._model,
                max_tokens=self._max_tokens,
            )
        except ProviderError as exc:
            # Includes ProviderTimeoutError (total deadline exceeded).
            raise TaskAnalysisError(
                "LLM provider failed during task analysis"
            ) from exc

        # Fail closed on anything that is not a small text verdict. No
        # attempt is made to salvage a truncated or oversized response:
        # a guessed complexity would silently drive routing/orchestration.
        if not isinstance(raw, str):
            raise TaskAnalysisError("Task analysis response had no text content")
        if len(raw) > self._max_response_chars:
            raise TaskAnalysisError("Task analysis response exceeded the size limit")

        try:
            normalized = raw.strip()

            if normalized.startswith("```"):
                lines = normalized.splitlines()

                if len(lines) < 3 or lines[-1].strip() != "```":
                    raise json.JSONDecodeError(
                        "Unclosed markdown code fence",
                        normalized,
                        0,
                    )

                if lines[0].strip() not in {"```", "```json"}:
                    raise json.JSONDecodeError(
                        "Unsupported markdown code fence",
                        normalized,
                        0,
                    )

                normalized = "\n".join(lines[1:-1]).strip()

            data = json.loads(normalized)
            return TaskAnalysisResult.model_validate(data)

        except (json.JSONDecodeError, ValueError) as exc:
            # The parser/validator message can quote the model's raw
            # output; it stays in the exception chain for server logs and
            # is not put in the client-facing error message.
            raise TaskAnalysisError(
                "Failed to parse task analysis response"
            ) from exc
