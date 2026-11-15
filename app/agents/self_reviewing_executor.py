"""Generate -> Review -> Pass, or Generate -> Review -> Correction ->
Review (Master Spec Sec. 32-33), bounded to max_corrections attempts
so this can never become an infinite loop (Sec. 33: "Never create
infinite self-correction loops").
"""
from app.agents.base_agent import BaseAgent
from app.agents.reviewer import Reviewer
from app.clients.llm.base import ChatMessage, LLMUsage
from app.core.logging import get_logger
from app.schemas.review import ToolEvidence
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


class ToolEvidenceRecorder:
    """Sits in front of the caller's on_tool_call callback and keeps
    what each tool actually returned, so the reviewer judges a draft
    against the execution record rather than against its own guess.
    Forwards everything unchanged, including the optional ``started``
    hook BaseAgent looks for."""

    def __init__(self, inner=None):
        self._inner = inner
        self.evidence: list[ToolEvidence] = []
        inner_started = getattr(inner, "started", None)
        if inner_started is not None:
            self.started = inner_started

    async def __call__(self, tool_id: str, arguments, result, succeeded: bool) -> None:
        self.evidence.append(
            ToolEvidence(
                tool_id=tool_id,
                arguments=arguments if isinstance(arguments, dict) else {},
                output="" if result is None else str(result),
                succeeded=bool(succeeded),
            )
        )
        if self._inner is not None:
            await self._inner(tool_id, arguments, result, succeeded)


class SelfReviewingExecutor:
    def __init__(
        self,
        agent: BaseAgent,
        reviewer: Reviewer,
        tool_registry: ToolRegistry,
        max_corrections: int = 1,
    ):
        self._agent = agent
        self._reviewer = reviewer
        self._tool_registry = tool_registry
        self._max_corrections = max_corrections

    async def run(
        self,
        history: list[ChatMessage],
        model: str | None = None,
        on_tool_call=None,
    ) -> tuple[str, LLMUsage]:
        original_task = history[-1]["content"] if history else ""
        working_history = list(history)
        total_usage = LLMUsage()
        recorder = ToolEvidenceRecorder(on_tool_call)
        on_tool_call = recorder

        draft, draft_usage = await self._agent.respond_with_tools(
            working_history, self._tool_registry, model=model, on_tool_call=on_tool_call
        )
        total_usage.input_tokens += draft_usage.input_tokens
        total_usage.output_tokens += draft_usage.output_tokens
        total_usage.total_tokens += draft_usage.total_tokens

        for attempt in range(self._max_corrections + 1):
            review = await self._reviewer.review(
                original_task, draft, tool_evidence=recorder.evidence
            )

            if review is None:
                # Reviewer itself couldn't run -- ship the draft as-is
                # rather than failing the task (see reviewer.py docstring).
                logger.info("self_review_skipped_using_unreviewed_draft")
                return draft, total_usage

            if review.passed:
                logger.info("self_review_passed", extra={"attempt": attempt})
                return draft, total_usage

            if attempt >= self._max_corrections:
                # Retry budget exhausted -- ship the best available
                # draft rather than discard real work or loop forever.
                logger.warning(
                    "self_review_correction_budget_exhausted",
                    extra={"attempts": attempt + 1},
                )
                return draft, total_usage

            logger.info("self_review_failed_attempting_correction", extra={"attempt": attempt})
            working_history = working_history + [
                {"role": "assistant", "content": draft},
                {
                    "role": "user",
                    "content": (
                        "That response was reviewed and needs correction. "
                        f"Reviewer feedback: {review.feedback}\n"
                        "Please provide a corrected response addressing this feedback."
                    ),
                },
            ]
            draft, draft_usage = await self._agent.respond_with_tools(
                working_history, self._tool_registry, model=model, on_tool_call=on_tool_call
            )
            total_usage.input_tokens += draft_usage.input_tokens
            total_usage.output_tokens += draft_usage.output_tokens
            total_usage.total_tokens += draft_usage.total_tokens

        return draft, total_usage
