"""Which plan an owner effectively has, and what it allows.

Rules (they exist to keep pre-billing behaviour intact):
* A USER without an entitled subscription is on the Free plan, whose
  limits are empty -- every limit then falls through to the existing
  platform defaults / per-user override, exactly as before billing.
* An ORGANIZATION without a subscription is "unbilled": no plan limits and
  no seat cap (organizations created before billing keep working).
* trialing/active entitle; past_due entitles only inside the grace window;
  everything else (incomplete, unpaid, canceled, expired) does not.
* Limit precedence everywhere: admin override > plan limit > platform default.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import PaymentRequiredError
from app.domain.billing.models import ENTITLED_STATUSES, Plan, Subscription
from app.domain.organizations.models import OrganizationInvitation, OrganizationMember
from app.repositories.billing_repository import BillingRepository

LIMIT_KEYS = (
    "monthly_tokens", "monthly_cost_usd", "daily_messages", "monthly_agent_runs",
    "monthly_sandbox_seconds", "storage_bytes", "monthly_api_requests",
)
# sso and audit_export are enforced (billed organizations only); priority_support is informational.
FEATURE_KEYS = ("priority_support", "audit_export", "sso")


@dataclass(frozen=True)
class EffectivePlan:
    plan: Plan | None
    subscription: Subscription | None
    source: str  # subscription | free | unbilled

    def limit(self, key: str) -> int | Decimal | None:
        """None = no plan opinion (inherit); 0 = unlimited; >0 = the cap."""
        if self.plan is None:
            return None
        value = (self.plan.limits or {}).get(key)
        if value is None:
            return None
        return Decimal(str(value)) if key == "monthly_cost_usd" else int(value)

    def has_feature(self, feature: str) -> bool:
        return self.plan is not None and bool((self.plan.features or {}).get(feature))

    @property
    def seats(self) -> int | None:
        """Seat cap for an organization; None = no cap."""
        if self.source != "subscription" or self.subscription is None:
            return None
        return self.subscription.seats


def is_entitled(sub: Subscription, settings: Settings, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if sub.status in ("trialing", "active"):
        # Admin-assigned (manual) plans carry their own end date.
        return not (sub.provider == "manual" and sub.current_period_end and sub.current_period_end <= now)
    if sub.status == "past_due":
        since = sub.past_due_since or now
        return now < since + timedelta(days=settings.billing_past_due_grace_days)
    return False


class EntitlementService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._repo = BillingRepository(session)
        self._settings = settings or get_settings()

    async def _resolve(self, account) -> tuple[Plan | None, Subscription | None]:
        if account is None:
            return None, None
        sub = await self._repo.live_subscription(account.id)
        if sub is not None and is_entitled(sub, self._settings):
            return await self._repo.plan_by_id(sub.plan_id), sub
        return None, None

    async def for_user(self, user_id: int) -> EffectivePlan:
        plan, sub = await self._resolve(await self._repo.account_for_user(user_id))
        if plan is not None:
            return EffectivePlan(plan, sub, "subscription")
        return EffectivePlan(await self._repo.plan_by_key("free"), None, "free")

    async def for_org(self, org_id: int) -> EffectivePlan:
        plan, sub = await self._resolve(await self._repo.account_for_org(org_id))
        if plan is not None:
            return EffectivePlan(plan, sub, "subscription")
        return EffectivePlan(None, None, "unbilled")

    async def require_feature(self, effective: EffectivePlan, feature: str) -> None:
        if not effective.has_feature(feature):
            raise PaymentRequiredError(f"Your plan does not include this feature ({feature}). Upgrade to use it.")

    async def ensure_org_feature(self, org_id: int, feature: str) -> None:
        """Billed organizations need the feature on their plan; unbilled
        (pre-billing) organizations are not restricted."""
        effective = await self.for_org(org_id)
        if effective.source == "subscription":
            await self.require_feature(effective, feature)

    # ----- seats ----------------------------------------------------------
    async def seats_in_use(self, org_id: int) -> int:
        """Members plus unexpired pending invitations (a reserved seat)."""
        members = (await self._session.execute(
            select(func.count(OrganizationMember.id)).where(OrganizationMember.organization_id == org_id)
        )).scalar_one()
        pending = (await self._session.execute(
            select(func.count(OrganizationInvitation.id)).where(
                OrganizationInvitation.organization_id == org_id, OrganizationInvitation.status == "pending",
                OrganizationInvitation.expires_at > func.now())
        )).scalar_one()
        return int(members) + int(pending)

    async def ensure_seat_for_invite(self, org_id: int) -> None:
        cap = (await self.for_org(org_id)).seats
        if cap is not None and await self.seats_in_use(org_id) + 1 > cap:
            raise PaymentRequiredError(
                f"All {cap} seats on your plan are in use. Add seats in billing before inviting more members."
            )

    async def ensure_seat_for_accept(self, org_id: int) -> None:
        """The accepted invitation already reserves its own seat."""
        cap = (await self.for_org(org_id)).seats
        if cap is not None and await self.seats_in_use(org_id) > cap:
            raise PaymentRequiredError(
                f"All {cap} seats on this organization's plan are in use. Ask an administrator to add seats."
            )
