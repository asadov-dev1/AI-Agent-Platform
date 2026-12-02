"""Team sharing of agents, workflows, goals and knowledge.

A share is the ONLY way a non-owner reaches another member's resource.
It requires (1) the sharer to own the resource, (2) the sharer to hold
the org permission for that kind, and (3) a live org membership on read.
Shares vanish with the sharer's membership (see OrganizationService)."""
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, NotFoundError, ValidationAppError
from app.core.org_permissions import OrgPermission, org_role_has
from app.domain.agents.models import CustomAgent
from app.domain.knowledge.models import KgEntity
from app.domain.proactive.models import ProactiveGoal
from app.domain.workflows.models import Workflow
from app.repositories.organization_repository import ShareRepository
from app.services.audit_service import AuditService
from app.services.organization_service import OrgContext

# resource_type -> (model, owner column)
_OWNER = {
    "agent": (CustomAgent, CustomAgent.owner_id),
    "workflow": (Workflow, Workflow.owner_id),
    "goal": (ProactiveGoal, ProactiveGoal.owner_id),
    "knowledge": (KgEntity, KgEntity.user_id),
}
_NEEDS_DEVELOPER = {"agent", "workflow"}


class OrganizationShareService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._shares = ShareRepository(session)
        self._audit = AuditService(session)

    async def share(self, ctx: OrgContext, user_id: int, resource_type: str, resource_id: int,
                    request: Request | None = None):
        model, owner_col = self._kind(resource_type)
        if not org_role_has(ctx.role, OrgPermission.resources_share):
            raise AuthorizationError("Your role cannot share resources")
        if resource_type in _NEEDS_DEVELOPER and not org_role_has(ctx.role, OrgPermission.developer_tools):
            raise AuthorizationError("Sharing agents and workflows requires the developer role")
        owned = await self._session.scalar(
            select(model.id).where(model.id == resource_id, owner_col == user_id)
        )
        if owned is None:
            raise NotFoundError("Resource not found")
        if resource_type == "agent" and await self._session.scalar(
            select(CustomAgent.marketplace_managed).where(CustomAgent.id == resource_id)
        ):
            # Installed marketplace agents are licensed per user: others install their own.
            raise ValidationAppError("Marketplace agents cannot be shared; teammates can install the listing")
        share = await self._shares.add(ctx.org.id, resource_type, resource_id, user_id)
        await self._audit.record(
            "org.resource_shared", actor_user_id=user_id, organization_id=ctx.org.id,
            resource_type=resource_type, resource_id=resource_id, request=request,
        )
        return share

    async def unshare(self, ctx: OrgContext, user_id: int, resource_type: str, resource_id: int,
                      request: Request | None = None) -> None:
        self._kind(resource_type)
        share = await self._shares.get(ctx.org.id, resource_type, resource_id)
        if share is None:
            raise NotFoundError("Share not found")
        if share.shared_by != user_id and not org_role_has(ctx.role, OrgPermission.resources_manage):
            raise AuthorizationError("Only the sharer or an organization admin can unshare this")
        await self._shares.remove(ctx.org.id, resource_type, resource_id)
        await self._audit.record(
            "org.resource_unshared", actor_user_id=user_id, organization_id=ctx.org.id,
            resource_type=resource_type, resource_id=resource_id, request=request,
        )

    async def list_shared(self, ctx: OrgContext, resource_type: str) -> list[dict]:
        """Rows of the shared resources of one kind, summarised (never the
        owner's private fields such as agent system prompts)."""
        model, _ = self._kind(resource_type)
        shares = await self._shares.list_for_org(ctx.org.id, resource_type)
        if not shares:
            return []
        ids = {s.resource_id: s for s in shares}
        rows = (await self._session.execute(select(model).where(model.id.in_(ids)))).scalars().all()
        return [self._summary(resource_type, row, ids[row.id]) for row in rows]

    async def clone_workflow(self, ctx: OrgContext, user_id: int, workflow_id: int, request: Request | None = None):
        """Copies a shared workflow into the caller's own account. The
        copy runs under the caller's identity and quotas; schedules,
        webhooks and chaining are NOT copied, so it never fires on its own."""
        if not org_role_has(ctx.role, OrgPermission.developer_tools):
            raise AuthorizationError("Cloning workflows requires the developer role")
        if await self._shares.get(ctx.org.id, "workflow", workflow_id) is None:
            raise NotFoundError("Shared workflow not found")
        source = await self._session.get(Workflow, workflow_id)
        if source is None:
            raise NotFoundError("Shared workflow not found")
        from app.repositories.workflow_repository import WorkflowRepository

        copy = await WorkflowRepository(self._session).add(
            owner_id=user_id, name=f"{source.name[:104]} (shared copy)", description=source.description,
            definition=source.definition,
        )
        await self._audit.record(
            "org.workflow_cloned", actor_user_id=user_id, organization_id=ctx.org.id,
            resource_type="workflow", resource_id=workflow_id, details={"copy_id": copy.id}, request=request,
        )
        return copy

    @staticmethod
    def _kind(resource_type: str):
        if resource_type not in _OWNER:
            raise ValidationAppError("resource_type must be agent, workflow, goal or knowledge")
        return _OWNER[resource_type]

    @staticmethod
    def _summary(resource_type: str, row, share) -> dict:
        base = {"resource_type": resource_type, "resource_id": row.id, "shared_by": share.shared_by,
                "shared_at": share.created_at}
        if resource_type == "agent":
            return {**base, "name": row.name, "description": row.description}
        if resource_type == "workflow":
            return {**base, "name": row.name, "description": row.description}
        if resource_type == "goal":
            return {**base, "name": row.title, "description": row.description[:500]}
        return {**base, "name": row.name, "description": row.description[:500]}
