"""Multi-model critic for autonomous goal runs.

The critic is the platform's ``Reviewer`` run against a model (and,
optionally, a provider) that is configured separately from the executing
agents, so an answer is not graded by the model that wrote it.

* Independent, fresh context: the critic sees only the step's task, the
  draft and the platform's own tool-call record -- never the executor's
  conversation, other steps' outputs or the planner's reasoning.
* Separate provider: with GOAL_CRITIC_BASE_URL/GOAL_CRITIC_API_KEY the
  critic calls another OpenAI-compatible endpoint with its own key (the
  primary provider's key is never sent there).
* Safe fallback: if the critic provider fails or returns an unusable
  verdict, the review is retried once on the primary provider with the
  fallback model; if that also fails the review is *skipped* (the run is
  not failed over a secondary check) and the skip is recorded in the
  decision log. A fallback is always labelled as such -- a verdict never
  silently comes from a different reviewer than the one reported.
"""
from dataclasses import dataclass, field

from app.agents.reviewer import Reviewer
from app.clients.llm.base import LLMClient, LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.review import ReviewResult, ToolEvidence

logger = get_logger(__name__)


@dataclass
class CriticOutcome:
    verdict: ReviewResult | None
    # "critic" (configured critic), "primary" (no separate critic), or
    # "fallback" (the critic was unavailable; fallback model answered).
    source: str
    model: str | None
    usage: LLMUsage = field(default_factory=LLMUsage)
    note: str = ""


def build_critic_client(settings: Settings) -> LLMClient | None:
    """A client for the critic's own provider, or None when the critic
    shares the primary provider."""
    if not settings.goal_critic_base_url:
        return None
    isolated = settings.model_copy(
        update={
            "openrouter_api_key": settings.goal_critic_api_key,
            "openrouter_base_url": settings.goal_critic_base_url,
            # Every critic call goes to the critic's endpoint.
            "groq_api_key": "",
            # The primary provider's fallback chain names models this
            # endpoint may not serve.
            "model_fallbacks": "{}",
        }
    )
    return FallbackLLMClient(OpenRouterClient(isolated), isolated)


def _add(total: LLMUsage, usage: LLMUsage) -> None:
    total.input_tokens += usage.input_tokens
    total.output_tokens += usage.output_tokens
    total.total_tokens += usage.total_tokens


class CriticPanel:
    def __init__(
        self,
        settings: Settings,
        primary: LLMClient,
        *,
        model: str | None,
        default_model: str,
        critic_client: LLMClient | None = None,
        isolated: bool = True,
    ):
        """isolated=False: review on the primary provider and model, as
        stored workflows always did; the critic settings are ignored."""
        self._primary = primary
        if not isolated:
            critic_client, model, settings = None, None, settings.model_copy(
                update={"goal_critic_base_url": None, "goal_critic_api_key": None, "goal_critic_model": None}
            )
        self._critic_client = critic_client if critic_client is not None else build_critic_client(settings)
        # A critic model on the primary provider also counts as "separate".
        self._model = model or settings.goal_critic_model
        self._separate = self._critic_client is not None or self._model is not None
        self._default_model = default_model
        self._fallback_model = settings.goal_critic_fallback_model or default_model

    @property
    def client(self) -> LLMClient:
        return self._critic_client if self._critic_client is not None else self._primary

    @property
    def model(self) -> str | None:
        return self._model if self._separate else None

    @property
    def usage_clients(self) -> list[LLMClient]:
        """Clients whose per-model usage must be costed (primary excluded)."""
        return [self._critic_client] if self._critic_client is not None else []

    async def review(
        self, *, task: str, draft: str, tool_evidence: list[ToolEvidence]
    ) -> CriticOutcome:
        usage = LLMUsage()
        reviewer = Reviewer(self.client, model=self.model)
        verdict = await reviewer.review(task=task, draft=draft, tool_evidence=tool_evidence)
        _add(usage, reviewer.last_usage)
        source = "critic" if self._separate else "primary"
        if verdict is not None or not self._separate:
            return CriticOutcome(verdict, source, self.model, usage)

        logger.warning("goal_critic_unavailable", extra={"reason": reviewer.last_failure})
        fallback = Reviewer(self._primary, model=self._fallback_model)
        verdict = await fallback.review(task=task, draft=draft, tool_evidence=tool_evidence)
        _add(usage, fallback.last_usage)
        return CriticOutcome(
            verdict,
            "fallback",
            self._fallback_model,
            usage,
            note=f"critic unavailable ({reviewer.last_failure or 'error'}); "
            + ("fallback model answered" if verdict else "fallback also failed, review skipped"),
        )
