"""Usage quotas: how much a user may consume, and the check that stops
new work once a limit is reached.

Limits are evaluated against data the platform already records:
``usage_records`` (tokens and cost, written by the worker from provider
responses) and ``executions`` (one per sent message). Windows are
calendar-based in UTC: the current month for tokens/cost, the current
day for messages.

The check runs BEFORE work is accepted. It is a budget gate, not a hard
real-time cap: usage is recorded when an execution finishes, so requests
already in flight when a limit is crossed still complete. 0 means
unlimited; a NULL per-user override inherits the platform default.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import QuotaExceededError
from app.repositories.quota_repository import QuotaRepository


@dataclass(frozen=True)
class QuotaStatus:
    monthly_token_limit: int
    monthly_tokens_used: int
    monthly_cost_limit_usd: Decimal
    monthly_cost_used_usd: Decimal
    daily_message_limit: int
    daily_messages_used: int
    month_started_at: datetime
    day_started_at: datetime
    has_override: bool
    # Plan-driven (billing): 0 = unlimited / no plan opinion.
    monthly_agent_runs_limit: int = 0
    monthly_agent_runs_used: int = 0
    plan_key: str | None = None

    def exceeded(self) -> str | None:
        """Name of the first limit that is reached, or None."""
        if self.daily_message_limit and self.daily_messages_used >= self.daily_message_limit:
            return "daily_messages"
        if self.monthly_token_limit and self.monthly_tokens_used >= self.monthly_token_limit:
            return "monthly_tokens"
        if (
            self.monthly_cost_limit_usd
            and self.monthly_cost_used_usd >= self.monthly_cost_limit_usd
        ):
            return "monthly_cost"
        if self.monthly_agent_runs_limit and self.monthly_agent_runs_used >= self.monthly_agent_runs_limit:
            return "monthly_agent_runs"
        return None


_MESSAGES = {
    "daily_messages": "Daily message limit reached. It resets at 00:00 UTC.",
    "monthly_tokens": "Monthly token quota reached. It resets on the 1st (UTC).",
    "monthly_cost": "Monthly spending limit reached. It resets on the 1st (UTC).",
    "monthly_agent_runs": "Monthly agent-run limit of your plan reached. It resets on the 1st (UTC).",
}


def _window_starts(now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.replace(day=1), day


class QuotaService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._repo = QuotaRepository(session)
        self._settings = settings or get_settings()

    async def get_status(self, user_id: int) -> QuotaStatus:
        """Limit precedence: admin per-user override > billing plan limit >
        platform default. A Free user has no plan limits, so they get exactly
        the pre-billing behaviour."""
        from app.services.entitlement_service import EntitlementService

        override = await self._repo.get(user_id)
        settings = self._settings
        effective = await EntitlementService(self._session, settings).for_user(user_id)

        def pick(override_value, plan_key, default):
            if override_value is not None:
                return override_value
            plan_value = effective.limit(plan_key)
            return default if plan_value is None else plan_value

        month_start, day_start = _window_starts()
        tokens, cost = await self._repo.usage_since(user_id, month_start)
        messages = await self._repo.messages_since(user_id, day_start)
        runs_limit = effective.limit("monthly_agent_runs") or 0
        return QuotaStatus(
            monthly_token_limit=int(
                pick(getattr(override, "monthly_token_limit", None), "monthly_tokens", settings.quota_default_monthly_tokens)
            ),
            monthly_tokens_used=tokens,
            monthly_cost_limit_usd=Decimal(
                pick(
                    getattr(override, "monthly_cost_limit_usd", None), "monthly_cost_usd",
                    settings.quota_default_monthly_cost_usd,
                )
            ),
            monthly_cost_used_usd=cost,
            daily_message_limit=int(
                pick(getattr(override, "daily_message_limit", None), "daily_messages", settings.quota_default_daily_messages)
            ),
            daily_messages_used=messages,
            month_started_at=month_start,
            day_started_at=day_start,
            has_override=override is not None,
            monthly_agent_runs_limit=int(runs_limit),
            monthly_agent_runs_used=await self._repo.messages_since(user_id, month_start) if runs_limit else 0,
            plan_key=effective.plan.key if effective.plan else None,
        )

    async def ensure_within_quota(self, user_id: int) -> None:
        """Raises QuotaExceededError (HTTP 429) if any limit is reached."""
        exceeded = (await self.get_status(user_id)).exceeded()
        if exceeded is not None:
            raise QuotaExceededError(_MESSAGES[exceeded], limit=exceeded)
