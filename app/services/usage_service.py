from decimal import ROUND_HALF_UP, Decimal

from app.core.config import get_settings
from app.core.logging import get_logger
from app.domain.usages.models import UsageRecord
from app.repositories.message_repository import MessageRepository
from app.repositories.usage_repository import UsageRepository
from app.schemas.usage import UsageSummary

logger = get_logger(__name__)

# cost_usd is stored with micro-dollar resolution (6 decimal places).
_COST_QUANTUM = Decimal("0.000001")

PRICING_CONFIGURED = "configured"
PRICING_UNCONFIGURED = "unconfigured"


def compute_cost_usd(
    input_tokens: int, output_tokens: int, pricing: dict[str, Decimal] | None
) -> str:
    """Cost of one execution as a fixed-point decimal string.

    Exact Decimal arithmetic, rounded half-up to a micro-dollar. With no
    pricing configured for the model the cost is "0.000000" -- callers
    record that the price was unknown rather than presenting it as free.
    """
    if pricing is None:
        return f"{Decimal(0):.6f}"
    cost = (
        Decimal(input_tokens) * pricing["input_per_token"]
        + Decimal(output_tokens) * pricing["output_per_token"]
    )
    return f"{cost.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP):.6f}"


class UsageService:
    def __init__(self, session):
        self._usage_repo = UsageRepository(session)
        self._message_repo = MessageRepository(session)

    async def record_usage(
        self,
        user_id: int,
        conversation_id: int | None,
        message_id: int | None,
        model_id: str,
        agent_id: str | None,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        usage_by_model: dict | None = None,
        source: dict | None = None,
    ):
        """Record token usage for one execution.

        Cost is computed server-side from trusted model pricing -- never
        accepted from the client. The price applied is snapshotted into
        the record's metadata, so a later price change never rewrites
        what an old execution cost; an unpriced model is recorded as
        pricing_status=unconfigured (and logged) instead of silently
        looking free.

        usage_by_model: per-model token breakdown ({model: LLMUsage}) when
        more than the selected model served the execution (model
        fallback). Each model is then costed at ITS OWN price and the
        breakdown is stored under metadata["models"]; ``model_id`` stays
        the model that was selected.

        source: what produced this usage when it is not a chat message
        (e.g. {"type": "workflow_run", "id": 7}); stored in metadata.
        """
        settings = get_settings()
        breakdown = usage_by_model or {}
        # Per-model costing only when a model other than the selected one
        # actually served part of the execution.
        if breakdown and set(breakdown) != {model_id}:
            total_cost = Decimal(0)
            models: dict[str, dict] = {}
            all_priced = True
            for model, usage in breakdown.items():
                pricing = settings.model_pricing_for(model)
                if pricing is None:
                    all_priced = False
                    logger.warning("usage_pricing_unconfigured", extra={"model_id": model})
                cost = compute_cost_usd(usage.input_tokens, usage.output_tokens, pricing)
                total_cost += Decimal(cost)
                models[model] = {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cost_usd": cost,
                    "pricing_status": (
                        PRICING_CONFIGURED if pricing is not None else PRICING_UNCONFIGURED
                    ),
                }
            metadata = {
                "pricing_status": PRICING_CONFIGURED if all_priced else PRICING_UNCONFIGURED,
                "models": models,
            }
            cost_usd = f"{total_cost:.6f}"
        else:
            pricing = settings.model_pricing_for(model_id)
            if pricing is None:
                logger.warning("usage_pricing_unconfigured", extra={"model_id": model_id})
                metadata = {"pricing_status": PRICING_UNCONFIGURED}
            else:
                metadata = {
                    "pricing_status": PRICING_CONFIGURED,
                    "input_per_token": format(pricing["input_per_token"], "f"),
                    "output_per_token": format(pricing["output_per_token"], "f"),
                }
            cost_usd = compute_cost_usd(input_tokens, output_tokens, pricing)
        if source:
            metadata["source"] = source

        usage = await self._usage_repo.add(
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            model_id=model_id,
            agent_id=agent_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            metadata=metadata,
        )
        return usage

    async def get_summary(self, user_id: int) -> UsageSummary:
        """Get usage summary for a user."""
        summary = await self._usage_repo.get_summary_by_user(user_id)
        return UsageSummary(
            total_messages=summary["total_messages"],
            total_tokens=summary["total_tokens"],
            total_cost_usd=summary["total_cost_usd"],
        )

    async def get_recent_usage(
        self, user_id: int, before_id: int | None = None, limit: int = 50
    ) -> list[UsageRecord]:
        """Get recent usage records for a user."""
        return await self._usage_repo.get_by_user(
            user_id=user_id, before_id=before_id, limit=limit
        )
