"""Usage metering for billing: one read model over the platform's
durable sources, plus an idempotent ledger for resources nothing else
records.

Sources (each the single source of truth for its resource -- nothing is
copied or double-counted):
  llm_tokens / llm_cost_usd -> usage_records  (written once per message, UNIQUE message_id)
  agent_runs                -> executions
  sandbox_seconds           -> sandboxes (completed_at - started_at)
  storage_bytes             -> project_files (a gauge, not a flow)
  api_requests              -> usage_meter_events (hourly accumulating rows)

Usage is always measured server-side. Nothing here accepts a client
figure. Recording the ledger can never fail the request it observes.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import QuotaExceededError
from app.core.logging import get_logger
from app.repositories.usage_meter_repository import UsageMeterRepository
from app.services.entitlement_service import EffectivePlan, EntitlementService

logger = get_logger(__name__)


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def day_start(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class MeterLine:
    meter: str
    label: str
    used: Decimal
    limit: Decimal | None   # None/0 => unlimited
    unit: str
    window: str             # month | day | current

    @property
    def exceeded(self) -> bool:
        return bool(self.limit) and self.used >= self.limit


_MESSAGES = {
    "monthly_agent_runs": "Monthly agent-run limit of your plan reached. It resets on the 1st (UTC).",
    "monthly_sandbox_seconds": "Monthly sandbox execution time of your plan is used up. It resets on the 1st (UTC).",
    "storage_bytes": "Storage limit of your plan reached. Delete files or upgrade your plan.",
    "monthly_api_requests": "Monthly API request limit of your plan reached. It resets on the 1st (UTC).",
}


_METER_KEYS = {"agent_runs": "monthly_agent_runs", "sandbox_seconds": "monthly_sandbox_seconds",
               "storage_bytes": "storage_bytes", "api_requests": "monthly_api_requests"}
_ORG_MESSAGES = {
    "monthly_agent_runs": "Your organization's monthly agent-run limit is reached. It resets on the 1st (UTC).",
    "monthly_sandbox_seconds": "Your organization's monthly sandbox execution time is used up. It resets on the 1st (UTC).",
    "storage_bytes": "Your organization's storage limit is reached. Delete files or upgrade the organization's plan.",
    "monthly_api_requests": "Your organization's monthly API request limit is reached. It resets on the 1st (UTC).",
}


class UsageMeterService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._repo = UsageMeterRepository(session)
        self._settings = settings or get_settings()
        self._entitlements = EntitlementService(session, self._settings)

    # ----- write ----------------------------------------------------------
    async def record(self, meter: str, quantity: Decimal | int | float, *, idempotency_key: str,
                     user_id: int | None = None, organization_id: int | None = None,
                     resource_type: str | None = None, resource_id: str | int | None = None,
                     metadata: dict | None = None, accumulate: bool = False,
                     occurred_at: datetime | None = None) -> bool:
        """Idempotent. Returns True only when quantity was newly recorded."""
        qty = Decimal(str(quantity))
        if qty < 0:
            raise ValueError("quantity must be non-negative")
        return await self._repo.record(
            meter=meter, quantity=qty, idempotency_key=idempotency_key, user_id=user_id,
            organization_id=organization_id, resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id)[:64],
            metadata=metadata or {}, occurred_at=occurred_at, accumulate=accumulate,
        )

    async def record_api_request(self, user_id: int, api_key_id: int, now: datetime | None = None) -> None:
        """One accumulating row per (key, hour): bounded growth, exact count."""
        now = now or datetime.now(timezone.utc)
        bucket = now.replace(minute=0, second=0, microsecond=0)
        try:
            async with self._session.begin_nested():
                await self.record(
                    "api_requests", 1, idempotency_key=f"api:{api_key_id}:{bucket:%Y%m%d%H}", user_id=user_id,
                    resource_type="api_key", resource_id=api_key_id, accumulate=True, occurred_at=bucket,
                )
        except Exception as exc:  # metering must never fail the request it observes
            logger.warning("api_request_metering_failed: %s: %s", type(exc).__name__, str(exc)[:300], extra={"api_key_id": api_key_id})

    # ----- read -----------------------------------------------------------
    async def user_usage(self, user_id: int, effective: EffectivePlan | None = None) -> list[MeterLine]:
        effective = effective or await self._entitlements.for_user(user_id)
        month, day = month_start(), day_start()
        tokens, cost = await self._repo.llm_usage(month, user_id=user_id)
        runs_month = await self._repo.agent_runs(month, user_id=user_id)
        runs_day = await self._repo.agent_runs(day, user_id=user_id)
        sandbox = await self._repo.sandbox_seconds(month, user_id=user_id)
        storage = await self._repo.storage_bytes(user_id=user_id)
        api = await self._repo.ledger_total("api_requests", month, user_id=user_id)
        return self._lines(effective, tokens, cost, runs_day, runs_month, sandbox, storage, api)

    async def org_usage(self, org_id: int, effective: EffectivePlan | None = None) -> list[MeterLine]:
        """Consolidated across every current member's org-scoped activity."""
        from app.repositories.organization_repository import OrganizationQuotaRepository
        from app.domain.organizations.models import OrganizationMember  # noqa: F401

        effective = effective or await self._entitlements.for_org(org_id)
        month, day = month_start(), day_start()
        quotas = OrganizationQuotaRepository(self._session)
        tokens, cost = await quotas.usage_since(org_id, month)
        runs_month = await quotas.messages_since(org_id, month)
        runs_day = await quotas.messages_since(org_id, day)
        members = await self._repo.member_ids(org_id)
        sandbox = Decimal(0)
        storage = 0
        for uid in members:
            sandbox += await self._repo.sandbox_seconds(month, user_id=uid)
            storage += await self._repo.storage_bytes(user_id=uid)
        api = await self._repo.ledger_total("api_requests", month, user_ids=members) if members else Decimal(0)
        return self._lines(effective, tokens, cost, runs_day, runs_month, sandbox, storage, api)

    def _lines(self, eff: EffectivePlan, tokens, cost, runs_day, runs_month, sandbox, storage, api) -> list[MeterLine]:
        def lim(key):
            value = eff.limit(key)
            return None if value is None else Decimal(value)

        s = self._settings
        return [
            MeterLine("llm_tokens", "Model tokens", Decimal(tokens),
                      lim("monthly_tokens") if eff.limit("monthly_tokens") is not None else Decimal(s.quota_default_monthly_tokens),
                      "tokens", "month"),
            MeterLine("llm_cost_usd", "Model/provider cost", cost,
                      lim("monthly_cost_usd") if eff.limit("monthly_cost_usd") is not None else Decimal(s.quota_default_monthly_cost_usd),
                      "USD", "month"),
            MeterLine("daily_messages", "Messages today", Decimal(runs_day),
                      lim("daily_messages") if eff.limit("daily_messages") is not None else Decimal(s.quota_default_daily_messages),
                      "messages", "day"),
            MeterLine("agent_runs", "Agent runs", Decimal(runs_month), lim("monthly_agent_runs"), "runs", "month"),
            MeterLine("sandbox_seconds", "Sandbox execution", Decimal(sandbox).quantize(Decimal("1")), lim("monthly_sandbox_seconds"), "seconds", "month"),
            MeterLine("storage_bytes", "Storage", Decimal(storage), lim("storage_bytes"), "bytes", "current"),
            MeterLine("api_requests", "API requests", api, lim("monthly_api_requests"), "requests", "month"),
        ]

    # ----- enforcement ----------------------------------------------------
    async def ensure_available(self, user_id: int, meter: str, *, extra: int = 0) -> None:
        """Raise QuotaExceededError when the user's PLAN limit for ``meter``
        (agent_runs | sandbox_seconds | storage_bytes | api_requests) is reached.
        No plan limit => no-op (Free users behave exactly as before)."""
        key = {"agent_runs": "monthly_agent_runs", "sandbox_seconds": "monthly_sandbox_seconds",
               "storage_bytes": "storage_bytes", "api_requests": "monthly_api_requests"}[meter]
        effective = await self._entitlements.for_user(user_id)
        limit = effective.limit(key)
        if not limit:
            return
        month = month_start()
        used = {
            "agent_runs": lambda: self._repo.agent_runs(month, user_id=user_id),
            "sandbox_seconds": lambda: self._repo.sandbox_seconds(month, user_id=user_id),
            "storage_bytes": lambda: self._repo.storage_bytes(user_id=user_id),
            "api_requests": lambda: self._repo.ledger_total("api_requests", month, user_id=user_id),
        }[meter]
        current = Decimal(await used())
        if (current + extra > Decimal(limit)) if extra else (current >= Decimal(limit)):
            raise QuotaExceededError(_MESSAGES[key], limit=key)

    # ----- organization enforcement ---------------------------------------
    async def _org_used(self, org_id: int, meter: str) -> Decimal:
        """Consolidated org consumption, measured exactly as ``org_usage``
        reports it (every current member's activity), so the number a user
        sees on the billing page is the number the gate enforces."""
        month = month_start()
        members = await self._repo.member_ids(org_id)
        if meter == "sandbox_seconds":
            total = Decimal(0)
            for uid in members:
                total += Decimal(await self._repo.sandbox_seconds(month, user_id=uid))
            return total
        if meter == "storage_bytes":
            total = Decimal(0)
            for uid in members:
                total += Decimal(await self._repo.storage_bytes(user_id=uid))
            return total
        if meter == "api_requests":
            return await self._repo.ledger_total("api_requests", month, user_ids=members) if members else Decimal(0)
        if meter == "agent_runs":
            from app.repositories.organization_repository import OrganizationQuotaRepository

            return Decimal(await OrganizationQuotaRepository(self._session).messages_since(org_id, month))
        raise ValueError(f"unknown meter {meter}")

    async def ensure_org_available(self, org_id: int, meter: str, *, extra: int = 0) -> None:
        """Hard limit for a BILLED organization's plan. Unbilled (pre-billing)
        organizations and plans without a limit for the meter are unrestricted."""
        key = _METER_KEYS[meter]
        effective = await self._entitlements.for_org(org_id)
        if effective.source != "subscription":
            return
        limit = effective.limit(key)
        if not limit:
            return
        current = await self._org_used(org_id, meter)
        if (current + extra > Decimal(limit)) if extra else (current >= Decimal(limit)):
            raise QuotaExceededError(_ORG_MESSAGES[key], limit=f"org_{key}")

    async def ensure_project_org_available(self, project_id: int | None, meter: str, *, extra: int = 0) -> None:
        """Gate for work done inside a project: applies the owning organization's
        limit, if the project belongs to one."""
        if project_id is None:
            return
        from app.services.organization_policy_service import OrganizationPolicyService

        org = await OrganizationPolicyService(self._session).org_of_project(project_id)
        if org is not None:
            await self.ensure_org_available(org.id, meter, extra=extra)

    async def ensure_user_orgs_available(self, user_id: int, meter: str) -> None:
        """Gate for work with no project context (API-key calls): every billed
        organization the caller belongs to must still have headroom."""
        for org_id in await self._repo.org_ids_of_user(user_id):
            await self.ensure_org_available(org_id, meter)
