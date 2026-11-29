"""Organization policies, team quotas and usage analytics, and the
enforcement hook the chat / integration paths call.

Quota semantics deliberately mirror the per-user QuotaService (NULL or
0 = unlimited; month and day windows in UTC) and are evaluated IN ADDITION
to it: a message in an organization project must clear the user's own
quota and the team's. Personal projects are never counted against a team.
"""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, MfaRequiredError, NotFoundError, QuotaExceededError, ValidationAppError
from app.core.org_permissions import OrgPermission, org_role_has
from app.domain.organizations.models import Organization, OrganizationMember
from app.domain.workspaces.models import Project, Workspace
from app.repositories.organization_repository import (
    MfaRepository, OrganizationQuotaRepository, PolicyRepository,
)
from app.services.audit_service import AuditService
from app.services.organization_service import OrgContext

MAX_POLICY_ENTRIES = 200


def _windows(now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.replace(day=1), day


@dataclass(frozen=True)
class OrgQuotaStatus:
    monthly_token_limit: int
    monthly_tokens_used: int
    monthly_cost_limit_usd: Decimal
    monthly_cost_used_usd: Decimal
    daily_message_limit: int
    daily_messages_used: int
    member_daily_message_limit: int
    member_daily_messages_used: int | None

    def exceeded(self) -> str | None:
        if self.daily_message_limit and self.daily_messages_used >= self.daily_message_limit:
            return "org_daily_messages"
        if self.member_daily_message_limit and self.member_daily_messages_used is not None \
                and self.member_daily_messages_used >= self.member_daily_message_limit:
            return "org_member_daily_messages"
        if self.monthly_token_limit and self.monthly_tokens_used >= self.monthly_token_limit:
            return "org_monthly_tokens"
        if self.monthly_cost_limit_usd and self.monthly_cost_used_usd >= self.monthly_cost_limit_usd:
            return "org_monthly_cost"
        return None


_QUOTA_MESSAGES = {
    "org_daily_messages": "Your organization's daily message limit is reached. It resets at 00:00 UTC.",
    "org_member_daily_messages": "Your daily message limit for this organization is reached. It resets at 00:00 UTC.",
    "org_monthly_tokens": "Your organization's monthly token quota is reached. It resets on the 1st (UTC).",
    "org_monthly_cost": "Your organization's monthly spending limit is reached. It resets on the 1st (UTC).",
}


class OrganizationPolicyService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._policies = PolicyRepository(session)
        self._quotas = OrganizationQuotaRepository(session)
        self._audit = AuditService(session)

    # ----- administration -------------------------------------------------

    async def get_policies(self, org: Organization) -> dict:
        return {
            "agent_policy_mode": org.agent_policy_mode,
            "allowed_agents": await self._policies.subjects(org.id, "agent"),
            "integration_policy_mode": org.integration_policy_mode,
            "allowed_integrations": await self._policies.subjects(org.id, "integration"),
        }

    async def set_policies(self, ctx: OrgContext, actor_id: int, payload: dict, request: Request | None = None) -> dict:
        org = ctx.org
        for kind, mode_field, list_field in (
            ("agent", "agent_policy_mode", "allowed_agents"),
            ("integration", "integration_policy_mode", "allowed_integrations"),
        ):
            if payload.get(mode_field) is not None:
                setattr(org, mode_field, payload[mode_field])
            if payload.get(list_field) is not None:
                subjects = [s.strip() for s in payload[list_field] if s and s.strip()]
                if len(subjects) > MAX_POLICY_ENTRIES:
                    raise ValidationAppError("Too many policy entries")
                await self._policies.replace(org.id, kind, subjects)
        await self._session.flush()
        await self._audit.record(
            "org.policies_updated", actor_user_id=actor_id, organization_id=org.id,
            resource_type="organization", resource_id=org.id,
            details={k: payload[k] for k in payload if payload[k] is not None}, request=request,
        )
        return await self.get_policies(org)

    async def set_security(self, ctx: OrgContext, actor_id: int, require_mfa: bool | None,
                           session_max_age_hours: int | None, clear_session_limit: bool,
                           request: Request | None = None) -> Organization:
        org = ctx.org
        if require_mfa is True and not await self._mfa_ok(org.id, actor_id):
            # Prevents the admin locking themselves out of their own org.
            raise ValidationAppError("Enable multi-factor authentication on your own account before enforcing it")
        if require_mfa is not None:
            org.require_mfa = require_mfa
        if clear_session_limit:
            org.session_max_age_hours = None
        elif session_max_age_hours is not None:
            if not 1 <= session_max_age_hours <= 24 * 90:
                raise ValidationAppError("Session limit must be between 1 hour and 90 days")
            org.session_max_age_hours = session_max_age_hours
        await self._session.flush()
        await self._audit.record(
            "org.security_updated", actor_user_id=actor_id, organization_id=org.id,
            resource_type="organization", resource_id=org.id,
            details={"require_mfa": org.require_mfa, "session_max_age_hours": org.session_max_age_hours},
            request=request,
        )
        return org

    async def _mfa_ok(self, org_id: int, user_id: int) -> bool:
        from app.repositories.organization_repository import SsoRepository

        return await self._has_mfa(user_id) or await SsoRepository(self._session).has_identity(org_id, user_id)

    async def _has_mfa(self, user_id: int) -> bool:
        row = await MfaRepository(self._session).get(user_id)
        return row is not None and row.enabled_at is not None

    async def set_quota(self, ctx: OrgContext, actor_id: int, limits: dict, request: Request | None = None):
        quota = await self._quotas.upsert(ctx.org.id, actor_id, **limits)
        await self._audit.record(
            "org.quota_updated", actor_user_id=actor_id, organization_id=ctx.org.id,
            resource_type="organization", resource_id=ctx.org.id,
            details={k: str(v) for k, v in limits.items()}, request=request,
        )
        return quota

    # ----- quota ----------------------------------------------------------

    async def quota_status(self, org_id: int, user_id: int | None = None) -> OrgQuotaStatus:
        quota = await self._quotas.get(org_id)
        month, day = _windows()
        tokens, cost = await self._quotas.usage_since(org_id, month)
        messages = await self._quotas.messages_since(org_id, day)
        member_messages = await self._quotas.messages_since(org_id, day, user_id) if user_id else None

        from app.services.entitlement_service import EntitlementService

        effective = await EntitlementService(self._session).for_org(org_id)
        plan_key = {"monthly_token_limit": "monthly_tokens", "monthly_cost_limit_usd": "monthly_cost_usd",
                    "daily_message_limit": "daily_messages"}

        def pick(name):
            # Admin-set org quota > the org's plan limit > unlimited.
            value = getattr(quota, name, None) if quota else None
            if value is None and name in plan_key:
                value = effective.limit(plan_key[name])
            return 0 if value is None else value

        return OrgQuotaStatus(
            monthly_token_limit=int(pick("monthly_token_limit")), monthly_tokens_used=tokens,
            monthly_cost_limit_usd=Decimal(pick("monthly_cost_limit_usd")), monthly_cost_used_usd=cost,
            daily_message_limit=int(pick("daily_message_limit")), daily_messages_used=messages,
            member_daily_message_limit=int(pick("member_daily_message_limit")),
            member_daily_messages_used=member_messages,
        )

    # ----- analytics ------------------------------------------------------

    async def usage_summary(self, org_id: int, days: int) -> dict:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        tokens, cost = await self._quotas.usage_since(org_id, since)
        return {
            "period_days": days,
            "total_tokens": tokens,
            "total_cost_usd": cost,
            "messages": await self._quotas.messages_since(org_id, since),
            "by_member": await self._quotas.per_member_usage(org_id, since),
            "by_day": await self._quotas.daily_usage(org_id, since),
        }

    # ----- enforcement (called from chat / integration paths) -------------

    async def org_of_project(self, project_id: int | None) -> Organization | None:
        if project_id is None:
            return None
        return (await self._session.execute(
            select(Organization)
            .join(Workspace, Workspace.organization_id == Organization.id)
            .join(Project, Project.workspace_id == Workspace.id)
            .where(Project.id == project_id)
        )).scalar_one_or_none()

    async def _membership(self, org: Organization, user_id: int) -> OrganizationMember:
        member = (await self._session.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org.id, OrganizationMember.user_id == user_id)
        )).scalar_one_or_none()
        if member is None or org.status != "active":
            raise NotFoundError("Not found")
        if org.require_mfa and not await self._mfa_ok(org.id, user_id):
            raise MfaRequiredError(
                "This organization requires multi-factor authentication. Enable it in your security settings.")
        return member

    async def ensure_can_chat(self, user_id: int, project_id: int | None, agent_ref: str | None = None) -> None:
        """No-op for personal projects. For organization projects: the
        caller must be an active, MFA-compliant member with write access,
        the agent must satisfy the allowlist and team quotas must hold."""
        org = await self.org_of_project(project_id)
        if org is None:
            return
        member = await self._membership(org, user_id)
        if not org_role_has(member.role, OrgPermission.content_write):
            raise AuthorizationError("Your organization role is read-only")
        if agent_ref is not None:
            await self.ensure_agent_allowed(org, agent_ref)
        status = await self.quota_status(org.id, user_id)
        exceeded = status.exceeded()
        if exceeded is not None:
            raise QuotaExceededError(_QUOTA_MESSAGES[exceeded], limit=exceeded)

    async def ensure_can_write(self, user_id: int, project_id: int | None) -> None:
        org = await self.org_of_project(project_id)
        if org is None:
            return
        member = await self._membership(org, user_id)
        if not org_role_has(member.role, OrgPermission.content_write):
            raise AuthorizationError("Your organization role is read-only")

    async def ensure_agent_for_project(self, project_id: int | None, agent_ref: str) -> None:
        org = await self.org_of_project(project_id)
        if org is not None:
            await self.ensure_agent_allowed(org, agent_ref)

    async def agent_policy_for_project(self, project_id: int | None) -> Callable[[str], bool]:
        """A predicate telling whether an agent may run in ``project_id``,
        evaluated once (one read of the policy) for an execution.

        Execution paths choose agents after the send-time check -- the
        orchestration specialists, workflow step agents, a goal planner's
        delegations and their fallbacks -- so they ask this predicate
        before running any of them. Personal projects and organizations
        without an allowlist permit every agent."""
        org = await self.org_of_project(project_id)
        if org is None or org.agent_policy_mode != "allowlist":
            return lambda _agent_ref: True
        allowed = frozenset(await self._policies.subjects(org.id, "agent"))
        return lambda agent_ref: agent_ref in allowed

    async def ensure_agent_allowed(self, org: Organization, agent_ref: str) -> None:
        if org.agent_policy_mode == "allowlist" and agent_ref not in await self._policies.subjects(org.id, "agent"):
            raise AuthorizationError("This agent is not permitted by your organization's policy")

    async def ensure_integration_allowed(self, user_id: int, project_id: int | None, provider: str) -> None:
        org = await self.org_of_project(project_id)
        if org is None:
            return
        await self._membership(org, user_id)
        if org.integration_policy_mode == "allowlist" and provider not in await self._policies.subjects(
            org.id, "integration"
        ):
            raise AuthorizationError("This integration is not permitted by your organization's policy")
