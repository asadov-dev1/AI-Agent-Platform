"""Provider cost visibility and attribution.

Source of truth is ``usage_records`` (one row per completed assistant message,
cost computed server-side from provider-reported tokens). Attribution:

* per user      -> usage_records.user_id
* per org       -> the conversation's project -> workspace -> organization
                   (same rule the org quota uses; personal usage is never
                   attributed to an organization)
* per model     -> usage_records.model_id (the model actually billed, which is
                   the fallback model when fallback occurred)

Budget scans are bounded to the top spenders of the current month so the
evaluation cost does not grow with the user base.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Conversation
from app.domain.usages.models import UsageRecord
from app.domain.workspaces.models import Project, Workspace

_COST = cast(UsageRecord.cost_usd, Numeric(18, 6))
BUDGET_SCAN_LIMIT = 200


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _money(value) -> str:
    return f"{Decimal(value or 0):.6f}"


class CostService:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def total(self, since: datetime) -> Decimal:
        return Decimal((await self._session.execute(
            select(func.coalesce(func.sum(_COST), 0)).where(UsageRecord.created_at >= since))).scalar_one())

    async def by_model(self, since: datetime, limit: int = 20) -> list[dict]:
        rows = await self._session.execute(
            select(UsageRecord.model_id, func.coalesce(func.sum(_COST), 0).label("cost"),
                   func.coalesce(func.sum(UsageRecord.total_tokens), 0), func.count(UsageRecord.id))
            .where(UsageRecord.created_at >= since).group_by(UsageRecord.model_id)
            .order_by(func.sum(_COST).desc()).limit(limit))
        return [{"model": m, "cost_usd": _money(c), "tokens": int(t), "requests": int(n)} for m, c, t, n in rows]

    async def by_day(self, days: int) -> list[dict]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
        day = func.date_trunc("day", UsageRecord.created_at)
        rows = await self._session.execute(
            select(day, func.coalesce(func.sum(_COST), 0)).where(UsageRecord.created_at >= since)
            .group_by(day).order_by(day))
        return [{"day": d.date().isoformat(), "cost_usd": _money(c)} for d, c in rows]

    async def top_users(self, since: datetime, limit: int = 20) -> list[dict]:
        rows = await self._session.execute(
            select(UsageRecord.user_id, func.coalesce(func.sum(_COST), 0).label("cost"),
                   func.coalesce(func.sum(UsageRecord.total_tokens), 0))
            .where(UsageRecord.created_at >= since).group_by(UsageRecord.user_id)
            .order_by(func.sum(_COST).desc()).limit(limit))
        return [{"user_id": u, "cost_usd": _money(c), "tokens": int(t)} for u, c, t in rows]

    async def top_orgs(self, since: datetime, limit: int = 20) -> list[dict]:
        rows = await self._session.execute(
            select(Workspace.organization_id, func.coalesce(func.sum(_COST), 0).label("cost"),
                   func.coalesce(func.sum(UsageRecord.total_tokens), 0))
            .join(Conversation, Conversation.id == UsageRecord.conversation_id)
            .join(Project, Project.id == Conversation.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(UsageRecord.created_at >= since, Workspace.organization_id.is_not(None))
            .group_by(Workspace.organization_id).order_by(func.sum(_COST).desc()).limit(limit))
        return [{"organization_id": o, "cost_usd": _money(c), "tokens": int(t)} for o, c, t in rows]

    async def overview(self, days: int = 30) -> dict:
        now = datetime.now(timezone.utc)
        month = month_start(now)
        since = now - timedelta(days=days)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return {
            "today_usd": _money(await self.total(day)), "month_to_date_usd": _money(await self.total(month)),
            "window_days": days, "by_day": await self.by_day(days),
            "by_model": await self.by_model(since), "top_users": await self.top_users(month),
            "top_organizations": await self.top_orgs(month),
        }

    # ----- budgets ----------------------------------------------------------
    async def user_budget_ratios(self, settings) -> list[tuple[int, Decimal, Decimal, Decimal]]:
        """(user_id, used, limit, ratio) for top spenders that HAVE a cost limit."""
        from app.services.quota_service import QuotaService

        out = []
        quota = QuotaService(self._session, settings)
        for row in await self.top_users(month_start(), BUDGET_SCAN_LIMIT):
            status = await quota.get_status(row["user_id"])
            if status.monthly_cost_limit_usd:
                used, limit = status.monthly_cost_used_usd, status.monthly_cost_limit_usd
                out.append((row["user_id"], used, limit, used / limit))
        return out

    async def org_budget_ratios(self) -> list[tuple[int, Decimal, Decimal, Decimal]]:
        from app.services.organization_policy_service import OrganizationPolicyService

        out = []
        policy = OrganizationPolicyService(self._session)
        for row in await self.top_orgs(month_start(), BUDGET_SCAN_LIMIT):
            status = await policy.quota_status(row["organization_id"])
            if status.monthly_cost_limit_usd:
                out.append((row["organization_id"], status.monthly_cost_used_usd, status.monthly_cost_limit_usd,
                            status.monthly_cost_used_usd / status.monthly_cost_limit_usd))
        return out
