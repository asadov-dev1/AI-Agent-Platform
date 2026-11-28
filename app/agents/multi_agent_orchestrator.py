"""Multi-Agent Orchestration (Master Spec Sec. 23-24).

Activates only when a task genuinely calls for more than one agent:
complexity == high AND TaskAnalyzer's required_agents resolves to more
than one distinct, real registry agent. This is not a fixed pipeline
run on every message -- most messages (general/low-complexity, or
high-complexity naming only one real agent) never orchestrate at all
and use the normal single-agent + Self-Review path.

Execution model: SEQUENTIAL, shared task context (Sec. 23) -- each
matched agent, in order, contributes a response given the original
request plus every prior agent's contribution so far, then a final
synthesis pass (using the originally-selected primary agent) produces
one unified answer from all contributions. Bounded to
_MAX_CONTRIBUTING_AGENTS so this can never become unbounded fan-out
(Sec. 23: "Set execution limits... token budgets... recursion/depth
limits").

Progress and recovery: ``on_agent_started`` fires before a specialist
runs and ``on_contribution`` after it finishes, so the worker can persist
which agent is working and what each one produced. The worker hands a
retried or recovered attempt the contributions an earlier attempt already
persisted (``prior_contributions``); those specialists are not run again,
so their tool calls (side effects) are not repeated. Failed specialists
are re-run.

Specialists run sequentially on purpose: each sees the earlier ones'
output (shared task context), and the worker's progress events go
through one database session, which is not safe for concurrent use.
Independent parallel branches belong to goal runs (app/workers/
goal_support.py), which have their own persisted per-step state.

Honest outcome: ``last_run_degraded`` lists what went wrong without
failing the run outright (``"synthesis_failed"`` when the final answer
is the raw contributions instead of a synthesis); the worker records it
on ``execution_completed`` so a degraded answer never looks like a clean
success.
"""
from app.agents.base_agent import BaseAgent
from app.agents.registry import (
    AgentDefinition,
    DEFAULT_AGENT,
    get_agent_by_id,
    get_agent_for_category,
    match_agent_ids_from_free_text,
)
from app.agents.reviewer import Reviewer
from app.agents.self_reviewing_executor import ToolEvidenceRecorder
from app.clients.llm.base import ChatMessage, LLMClient, LLMUsage
from app.clients.llm.exceptions import ProviderError
from app.core.logging import get_logger
from app.schemas.review import ToolEvidence
from app.schemas.task_analysis import ComplexityLevel, TaskAnalysisResult
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)

_MAX_CONTRIBUTING_AGENTS = 3

_SYNTHESIS_PROMPT_TEMPLATE = (
    "You are synthesizing a final answer from multiple specialist "
    "agents' contributions below into ONE coherent response to the "
    "user's original request. Do not simply concatenate them -- "
    "resolve overlaps and produce a single unified answer.\n\n"
    "Original request:\n{task}\n\n"
    "Specialist contributions:\n{contributions}"
)


def should_orchestrate(analysis: TaskAnalysisResult) -> list[str]:
    """Returns the matched agent ids to orchestrate across, or an
    empty list if this task doesn't genuinely call for multi-agent
    collaboration (the caller should use the normal single-agent path
    in that case)."""
    if analysis.complexity != ComplexityLevel.high:
        return []

    # Start with keyword-based matching on free-text agent roles.
    matched = match_agent_ids_from_free_text(analysis.required_agents)

    # Use task_category as a supplementary signal: it is a controlled
    # vocabulary (coding | research | writing | database | general)
    # that reliably maps to a registered agent, unlike the free-text
    # required_agents which can use arbitrary role names.
    category_agent = get_agent_for_category(analysis.task_category)
    if (
        category_agent.id != DEFAULT_AGENT.id
        and category_agent.id not in matched
    ):
        matched.append(category_agent.id)

    if len(matched) < 2:
        return []
    return matched[:_MAX_CONTRIBUTING_AGENTS]


class MultiAgentOrchestrator:
    def __init__(
        self,
        llm_client: LLMClient,
        tool_registry: ToolRegistry,
        reviewer: Reviewer | None = None,
        tool_context=None,
        approval_gate=None,
    ):
        self._llm_client = llm_client
        self._tool_registry = tool_registry
        self._reviewer = reviewer
        self._tool_context = tool_context
        self._approval_gate = approval_gate
        self.last_run_degraded: list[str] = []

    async def run(
        self,
        history: list[ChatMessage],
        agent_ids: list[str],
        primary_agent: AgentDefinition,
        model: str | None = None,
        on_contribution=None,
        on_tool_call=None,
        on_agent_started=None,
        prior_contributions: dict[str, str] | None = None,
    ) -> tuple[str, list[str], LLMUsage]:
        """Run sequential multi-agent orchestration.

        Returns (final_answer, failed_agent_ids, total_usage). Individual
        agent failures are recorded but do not crash the orchestration --
        remaining agents still contribute and synthesis proceeds from
        whatever contributions were collected. If every agent fails,
        final_answer is empty and failed_agent_ids lists all of them.

        on_tool_call is forwarded unchanged to every BaseAgent call
        (contributions, synthesis and correction) so the worker can
        persist per-tool execution events exactly as on the single-agent
        path. Each call goes through its own ToolEvidenceRecorder, which
        forwards to on_tool_call and keeps what the tools returned; the
        successful records behind the answer under review are handed to
        the synthesis reviewer (see Reviewer.review).
        """
        self.last_run_degraded: list[str] = []
        prior_contributions = prior_contributions or {}
        original_task = history[-1]["content"] if history else ""
        contributions: list[tuple[AgentDefinition, str]] = []
        failed_agent_ids: list[str] = []
        total_usage = LLMUsage()
        # Successful tool calls behind the text the reviewer will see.
        # Only calls made by an agent whose contribution was actually
        # collected (and by a synthesis pass that completed) count: a
        # failed agent's partial tool calls back nothing in the answer.
        tool_evidence: list[ToolEvidence] = []

        for index, agent_id in enumerate(agent_ids):
            agent_def = get_agent_by_id(agent_id)
            reused = prior_contributions.get(agent_def.id)
            if reused is not None:
                # Already produced and persisted by an earlier attempt of
                # this execution: reuse it, do not call the agent (or its
                # tools) again. No new event -- the original one stands.
                contributions.append((agent_def, reused))
                continue
            if on_agent_started is not None:
                await on_agent_started(agent_def, index + 1, len(agent_ids))
            agent = BaseAgent(
                self._llm_client,
                system_prompt=agent_def.system_prompt,
                allowed_tool_ids=agent_def.allowed_tool_ids,
                tool_context=self._tool_context,
                approval_gate=self._approval_gate,
            )

            context_note = "\n\n".join(
                f"[{prior_def.display_name}'s contribution]: {prior_text}"
                for prior_def, prior_text in contributions
            )
            contribution_history = list(history)
            if context_note:
                contribution_history = contribution_history + [
                    {
                        "role": "user",
                        "content": (
                            "For context, here is what other specialists have "
                            f"contributed so far:\n{context_note}\n\nNow provide "
                            "your own contribution to the original request."
                        ),
                    }
                ]

            recorder = ToolEvidenceRecorder(on_tool_call)
            try:
                contribution, agent_usage = await agent.respond_with_tools(
                    contribution_history,
                    self._tool_registry,
                    model=model,
                    on_tool_call=recorder,
                )
                total_usage.input_tokens += agent_usage.input_tokens
                total_usage.output_tokens += agent_usage.output_tokens
                total_usage.total_tokens += agent_usage.total_tokens
            except ProviderError as exc:
                # Individual agent failure: record it, continue with remaining agents.
                logger.warning(
                    "multi_agent_agent_failed",
                    extra={"agent_id": agent_def.id, "error": str(exc)},
                )
                failed_agent_ids.append(agent_def.id)
                if on_contribution is not None:
                    await on_contribution(agent_def, None, index + 1, error=str(exc))
                continue
            except Exception as exc:
                # Unexpected error from agent/tool execution.
                logger.exception(
                    "multi_agent_agent_unexpected_failure",
                    extra={"agent_id": agent_def.id, "error": str(exc)},
                )
                failed_agent_ids.append(agent_def.id)
                if on_contribution is not None:
                    await on_contribution(agent_def, None, index + 1, error=str(exc))
                continue

            logger.info(
                "multi_agent_contribution",
                extra={"agent_id": agent_def.id, "sequence": len(contributions)},
            )
            contributions.append((agent_def, contribution))
            tool_evidence.extend(item for item in recorder.evidence if item.succeeded)
            if on_contribution is not None:
                await on_contribution(agent_def, contribution, index + 1)

        # Synthesize from whatever contributions we collected.
        if not contributions:
            # All agents failed -- nothing to synthesize. The usage
            # accumulated by the failed attempts is still real spend.
            return "", failed_agent_ids, total_usage

        contributions_text = "\n\n".join(
            f"--- {agent_def.display_name} ---\n{text}" for agent_def, text in contributions
        )
        synthesis_agent = BaseAgent(
            self._llm_client,
            system_prompt=primary_agent.system_prompt,
            allowed_tool_ids=primary_agent.allowed_tool_ids,
            tool_context=self._tool_context,
            approval_gate=self._approval_gate,
        )
        synthesis_messages: list[ChatMessage] = [
            {
                "role": "user",
                "content": _SYNTHESIS_PROMPT_TEMPLATE.format(
                    task=original_task, contributions=contributions_text
                ),
            }
        ]
        synthesis_recorder = ToolEvidenceRecorder(on_tool_call)
        try:
            final_answer, synthesis_usage = await synthesis_agent.respond_with_tools(
                synthesis_messages,
                self._tool_registry,
                model=model,
                on_tool_call=synthesis_recorder,
            )
            total_usage.input_tokens += synthesis_usage.input_tokens
            total_usage.output_tokens += synthesis_usage.output_tokens
            total_usage.total_tokens += synthesis_usage.total_tokens
            tool_evidence.extend(
                item for item in synthesis_recorder.evidence if item.succeeded
            )
        except ProviderError as exc:
            # Synthesis failed -- return raw contributions as the answer.
            logger.warning(
                "multi_agent_synthesis_failed",
                extra={"error": str(exc)},
            )
            final_answer = contributions_text
            self.last_run_degraded.append("synthesis_failed")
        except Exception as exc:
            logger.exception(
                "multi_agent_synthesis_unexpected_failure",
                extra={"error": str(exc)},
            )
            final_answer = contributions_text
            self.last_run_degraded.append("synthesis_failed")

        # Self-review on synthesis (same bounded correction as before).
        # Skipped when synthesis failed: there is no synthesized answer to
        # correct, and a "corrected synthesis" would hide that failure.
        if self._reviewer is not None and not self.last_run_degraded:
            review = await self._reviewer.review(
                original_task, final_answer, tool_evidence=tool_evidence
            )
            if review is not None and not review.passed:
                logger.info("multi_agent_synthesis_failed_review_correcting")
                correction_messages = synthesis_messages + [
                    {"role": "assistant", "content": final_answer},
                    {
                        "role": "user",
                        "content": (
                            "That synthesized answer was reviewed and needs "
                            f"correction. Reviewer feedback: {review.feedback}\n"
                            "Please provide a corrected synthesis."
                        ),
                    },
                ]
                try:
                    final_answer, correction_usage = await synthesis_agent.respond_with_tools(
                        correction_messages,
                        self._tool_registry,
                        model=model,
                        on_tool_call=on_tool_call,
                    )
                    total_usage.input_tokens += correction_usage.input_tokens
                    total_usage.output_tokens += correction_usage.output_tokens
                    total_usage.total_tokens += correction_usage.total_tokens
                except Exception:
                    logger.exception("multi_agent_synthesis_correction_failed")
                    # Keep the pre-correction answer.

        return final_answer, failed_agent_ids, total_usage
