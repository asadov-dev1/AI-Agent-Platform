"""Organization lifecycle: creation, membership, roles, invitations,
ownership transfer, deletion and the shared-workspace materialisation.

Extends (does not replace) the existing identity, workspace and audit
systems: an organization OWNS workspaces; the existing workspace/project
membership tables stay the access mechanism, and ``org_visible``
(app/repositories/org_scope.py) gates them on live org membership.

Every mutation takes a row lock on the organization first, so the
"exactly one owner" invariant and invitation acceptance are race-free.
"""
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.entitlement_service import EntitlementService
from app.core.exceptions import (
    AuthorizationError, ConflictError, MfaRequiredError, NotFoundError, ValidationAppError,
)
from app.core.org_permissions import (
    PROJECT_ROLE_FOR, WORKSPACE_ROLE_FOR, OrgPermission, is_org_role, org_role_has, outranks,
)
from app.core.security import verify_password_async
from app.domain.organizations.models import Organization, OrganizationMember
from app.domain.users.models import User
from app.domain.workspaces.models import (
    Project, ProjectMember, Workspace, WorkspaceMember,
)
from app.repositories.organization_repository import (
    InvitationRepository, OrganizationMemberRepository, OrganizationRepository,
    MfaRepository, ShareRepository,
)
from app.repositories.user_repository import UserRepository
from app.services.audit_service import DENIED, AuditService

INVITATION_TTL = timedelta(days=7)
MAX_ORGS_OWNED_PER_USER = 10
MAX_MEMBERS = 1000
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,46}[a-z0-9])$")


@dataclass(frozen=True)
class OrgContext:
    org: Organization
    member: OrganizationMember

    @property
    def role(self) -> str:
        return self.member.role


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return base or "org"


class OrganizationService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self.orgs = OrganizationRepository(session)
        self.members = OrganizationMemberRepository(session)
        self.invitations = InvitationRepository(session)
        self.shares = ShareRepository(session)
        self.users = UserRepository(session)
        self.audit = AuditService(session)

    # ----- authorization --------------------------------------------------

    async def context(self, org_id: int, user: User) -> OrgContext:
        """The caller's membership in an ACTIVE organization. A non-member
        gets 404 (the organization's existence is not disclosed)."""
        org = await self.orgs.get(org_id)
        member = await self.members.get(org_id, user.id) if org is not None else None
        if org is None or member is None or org.status == "deleted":
            raise NotFoundError("Organization not found")
        if org.status == "suspended":
            raise AuthorizationError("This organization is suspended")
        return OrgContext(org, member)

    async def authorize(
        self, org_id: int, user: User, permission: OrgPermission, request: Request | None = None
    ) -> OrgContext:
        ctx = await self.context(org_id, user)
        if ctx.org.require_mfa and not await self._mfa_ok(ctx.org.id, user.id):
            raise MfaRequiredError(
                "This organization requires multi-factor authentication. Enable it in your security settings."
            )
        if getattr(getattr(request, "state", None), "api_key", None) is not None:
            raise AuthorizationError("API keys cannot administer organizations")
        if not org_role_has(ctx.role, permission):
            await self.audit.record(
                "org.permission_denied", actor_user_id=user.id, organization_id=org_id, outcome=DENIED,
                resource_type="organization", resource_id=org_id,
                details={"permission": permission.value, "role": ctx.role}, request=request,
            )
            await self._session.commit()
            raise AuthorizationError("You do not have permission to perform this action")
        return ctx

    async def _mfa_ok(self, org_id: int, user_id: int) -> bool:
        """Second factor satisfied: TOTP enrolled, or signed in through the
        organization's SSO (the identity provider enforces MFA there)."""
        from app.repositories.organization_repository import SsoRepository

        return await self._mfa_enabled(user_id) or await SsoRepository(self._session).has_identity(org_id, user_id)

    async def _mfa_enabled(self, user_id: int) -> bool:
        row = await MfaRepository(self._session).get(user_id)
        return row is not None and row.enabled_at is not None

    # ----- lifecycle ------------------------------------------------------

    async def create(self, user: User, name: str, slug: str | None, request: Request | None = None) -> Organization:
        name = name.strip()
        if not name:
            raise ValidationAppError("Organization name is required")
        slug = (slug or slugify(name)).lower()
        if not _SLUG_RE.match(slug):
            raise ValidationAppError("Slug must be 3-48 characters: lowercase letters, digits and hyphens")
        owned = [o for o, role in await self.orgs.list_for_user(user.id) if role == "owner"]
        if len(owned) >= MAX_ORGS_OWNED_PER_USER:
            raise ValidationAppError("Organization limit reached for this account")
        try:
            async with self._session.begin_nested():
                org = await self.orgs.create(name, slug, user.id)
        except IntegrityError as exc:
            raise ConflictError("That organization slug is already taken") from exc
        await self.audit.record(
            "org.created", actor_user_id=user.id, organization_id=org.id,
            resource_type="organization", resource_id=org.id, details={"slug": slug}, request=request,
        )
        return org

    async def update(self, ctx: OrgContext, actor: User, changes: dict, request: Request | None = None) -> Organization:
        org = ctx.org
        if "name" in changes and changes["name"] is not None:
            org.name = changes["name"].strip() or org.name
        await self._session.flush()
        await self.audit.record(
            "org.updated", actor_user_id=actor.id, organization_id=org.id,
            resource_type="organization", resource_id=org.id, details={"fields": sorted(changes)}, request=request,
        )
        return org

    async def delete(self, ctx: OrgContext, actor: User, slug_confirmation: str, password: str,
                     request: Request | None = None) -> None:
        if slug_confirmation != ctx.org.slug:
            raise ValidationAppError("Type the organization slug to confirm deletion")
        await self._reauthenticate(actor, password)
        org = await self.orgs.get(ctx.org.id, for_update=True)
        org.status = "deleted"
        org.deleted_at = datetime.now(timezone.utc)
        # Credentials and open invitations/shares end now; the bulk purge of
        # org-owned data waits out the retention window (organization_purge_service).
        from app.services.organization_purge_service import revoke_org_credentials

        await revoke_org_credentials(self._session, org.id)
        await self._session.flush()
        await self.audit.record(
            "org.deleted", actor_user_id=actor.id, organization_id=org.id,
            resource_type="organization", resource_id=org.id, request=request,
        )

    async def set_status(self, org_id: int, status: str, actor: User, request: Request | None = None) -> Organization:
        """Platform-admin suspend / reinstate (route guards with admin permission)."""
        org = await self.orgs.get(org_id, for_update=True)
        if org is None or org.status == "deleted":
            raise NotFoundError("Organization not found")
        org.status = status
        await self._session.flush()
        await self.audit.record(
            f"org.{'suspended' if status == 'suspended' else 'reinstated'}", actor_user_id=actor.id,
            organization_id=org.id, resource_type="organization", resource_id=org.id, request=request,
        )
        return org

    async def _reauthenticate(self, user: User, password: str) -> None:
        if not await verify_password_async(password, user.password_hash):
            raise AuthorizationError("Password confirmation failed")

    # ----- membership -----------------------------------------------------

    async def change_role(self, ctx: OrgContext, actor: User, target_user_id: int, new_role: str,
                          request: Request | None = None) -> OrganizationMember:
        if not is_org_role(new_role) or new_role == "owner":
            raise ValidationAppError("Role must be admin, developer, member or viewer (use ownership transfer for owner)")
        org = await self.orgs.get(ctx.org.id, for_update=True)
        target = await self.members.get(org.id, target_user_id)
        if target is None:
            raise NotFoundError("Member not found")
        if target.user_id == actor.id:
            raise ValidationAppError("You cannot change your own role")
        if target.role == "owner":
            raise AuthorizationError("The owner's role changes only through ownership transfer")
        # The actor must outrank both the member's current role and the
        # role being granted: nobody can promote to, or demote from, a
        # level at or above their own.
        if not (outranks(ctx.role, target.role) and outranks(ctx.role, new_role)):
            raise AuthorizationError("You can only manage roles below your own")
        old = target.role
        target.role = new_role
        await self._session.flush()
        await self._resync_member(org.id, target.user_id, new_role)
        await self.audit.record(
            "org.member_role_changed", actor_user_id=actor.id, organization_id=org.id,
            resource_type="user", resource_id=target.user_id, details={"from": old, "to": new_role}, request=request,
        )
        return target

    async def remove_member(self, ctx: OrgContext, actor: User, target_user_id: int,
                            request: Request | None = None) -> None:
        org = await self.orgs.get(ctx.org.id, for_update=True)
        target = await self.members.get(org.id, target_user_id)
        if target is None:
            raise NotFoundError("Member not found")
        if target.role == "owner":
            raise AuthorizationError("The owner cannot be removed; transfer ownership first")
        if target.user_id != actor.id and not outranks(ctx.role, target.role):
            raise AuthorizationError("You can only remove members below your own role")
        await self._detach_member(org, target_user_id)
        await self.audit.record(
            "org.member_left" if target_user_id == actor.id else "org.member_removed",
            actor_user_id=actor.id, organization_id=org.id,
            resource_type="user", resource_id=target_user_id, request=request,
        )

    async def leave(self, ctx: OrgContext, actor: User, request: Request | None = None) -> None:
        await self.remove_member(ctx, actor, actor.id, request)

    async def _detach_member(self, org: Organization, user_id: int) -> None:
        """Remove a member and everything that tied them to org data."""
        owner_id = org.owner_id
        workspace_ids = list((await self._session.execute(
            select(Workspace.id).where(Workspace.organization_id == org.id)
        )).scalars().all())
        if workspace_ids:
            project_ids = select(Project.id).where(Project.workspace_id.in_(workspace_ids))
            # Org-owned data they created stays with the organization.
            await self._session.execute(
                update(Workspace).where(Workspace.organization_id == org.id, Workspace.owner_id == user_id)
                .values(owner_id=owner_id)
            )
            await self._session.execute(
                update(Project).where(Project.workspace_id.in_(workspace_ids), Project.owner_id == user_id)
                .values(owner_id=owner_id)
            )
            await self._session.execute(
                delete(ProjectMember).where(ProjectMember.user_id == user_id, ProjectMember.project_id.in_(project_ids))
            )
            await self._session.execute(
                delete(WorkspaceMember).where(
                    WorkspaceMember.user_id == user_id, WorkspaceMember.workspace_id.in_(workspace_ids)
                )
            )
        await self.shares.remove_by_sharer(org.id, user_id)
        await self.members.remove(org.id, user_id)
        await self._session.flush()
        for ws_id in workspace_ids:  # new owner must still be a member of reassigned rows
            await self._ensure_member_rows(ws_id, owner_id, "owner")

    async def transfer_ownership(self, ctx: OrgContext, actor: User, new_owner_id: int, password: str,
                                 request: Request | None = None) -> Organization:
        if ctx.role != "owner":
            raise AuthorizationError("Only the owner can transfer ownership")
        await self._reauthenticate(actor, password)
        org = await self.orgs.get(ctx.org.id, for_update=True)
        if org.owner_id != actor.id:
            raise AuthorizationError("Only the owner can transfer ownership")
        if new_owner_id == actor.id:
            raise ValidationAppError("You already own this organization")
        target = await self.members.get(org.id, new_owner_id)
        if target is None:
            raise ValidationAppError("The new owner must already be a member of the organization")
        if org.require_mfa and not await self._mfa_enabled(new_owner_id):
            raise ValidationAppError("The new owner must enable multi-factor authentication first")
        previous = await self.members.get(org.id, actor.id)
        target.role = "owner"
        previous.role = "admin"
        org.owner_id = new_owner_id
        await self._session.flush()
        await self._resync_member(org.id, new_owner_id, "owner")
        await self._resync_member(org.id, actor.id, "admin")
        await self.audit.record(
            "org.ownership_transferred", actor_user_id=actor.id, organization_id=org.id,
            resource_type="user", resource_id=new_owner_id, details={"previous_owner": actor.id}, request=request,
        )
        return org

    # ----- invitations ----------------------------------------------------

    async def invite(self, ctx: OrgContext, actor: User, username: str, role: str,
                     request: Request | None = None):
        if role not in ("admin", "developer", "member", "viewer"):
            raise ValidationAppError("Invalid role")
        if not outranks(ctx.role, role):
            raise AuthorizationError("You can only invite members to a role below your own")
        org = await self.orgs.get(ctx.org.id, for_update=True)
        invitee = await self.users.get_by_username(username.strip())
        if invitee is None or not invitee.is_active:
            raise NotFoundError("No active account with that username")
        if await self.members.get(org.id, invitee.id) is not None:
            raise ConflictError("That user is already a member")
        if await self.members.count(org.id) >= MAX_MEMBERS:
            raise ValidationAppError("Organization member limit reached")
        await EntitlementService(self._session).ensure_seat_for_invite(org.id)
        existing = await self.invitations.get_pending(org.id, invitee.id)
        if existing is not None:
            if existing.expires_at > datetime.now(timezone.utc):
                raise ConflictError("An invitation is already pending for that user")
            existing.status = "expired"
            await self._session.flush()
        invitation = await self.invitations.create(
            organization_id=org.id, invitee_user_id=invitee.id, invited_by=actor.id, role=role,
            expires_at=datetime.now(timezone.utc) + INVITATION_TTL,
        )
        await self.audit.record(
            "org.invitation_created", actor_user_id=actor.id, organization_id=org.id,
            resource_type="invitation", resource_id=invitation.id,
            details={"invitee_user_id": invitee.id, "role": role}, request=request,
        )
        return invitation, invitee.username

    async def revoke_invitation(self, ctx: OrgContext, actor: User, invitation_id: int,
                                request: Request | None = None) -> None:
        invitation = await self.invitations.get(invitation_id, for_update=True)
        if invitation is None or invitation.organization_id != ctx.org.id:
            raise NotFoundError("Invitation not found")
        if invitation.status != "pending":
            raise ConflictError("Invitation is no longer pending")
        invitation.status = "revoked"
        invitation.resolved_at = datetime.now(timezone.utc)
        await self._session.flush()
        await self.audit.record(
            "org.invitation_revoked", actor_user_id=actor.id, organization_id=ctx.org.id,
            resource_type="invitation", resource_id=invitation.id, request=request,
        )

    async def respond(self, user: User, invitation_id: int, accept: bool, request: Request | None = None):
        """Invitee accepts / declines. Only the addressed account can."""
        invitation = await self.invitations.get(invitation_id, for_update=True)
        if invitation is None or invitation.invitee_user_id != user.id:
            raise NotFoundError("Invitation not found")
        if invitation.status != "pending":
            raise ConflictError("Invitation is no longer pending")
        now = datetime.now(timezone.utc)
        if invitation.expires_at <= now:
            invitation.status = "expired"
            invitation.resolved_at = now
            await self._session.flush()
            await self._session.commit()
            raise ConflictError("Invitation has expired")
        org = await self.orgs.get(invitation.organization_id, for_update=True)
        if org is None or org.status != "active":
            raise ConflictError("Organization is not accepting members")
        invitation.resolved_at = now
        if not accept:
            invitation.status = "declined"
            await self._session.flush()
            await self.audit.record(
                "org.invitation_declined", actor_user_id=user.id, organization_id=org.id,
                resource_type="invitation", resource_id=invitation.id, request=request,
            )
            return invitation, None
        if org.require_mfa and not await self._mfa_ok(org.id, user.id):
            raise MfaRequiredError("This organization requires multi-factor authentication; enable it before joining.")
        await EntitlementService(self._session).ensure_seat_for_accept(org.id)
        invitation.status = "accepted"
        member = await self.members.add(org.id, user.id, invitation.role)
        await self._resync_member(org.id, user.id, invitation.role)
        await self.audit.record(
            "org.invitation_accepted", actor_user_id=user.id, organization_id=org.id,
            resource_type="invitation", resource_id=invitation.id, details={"role": invitation.role}, request=request,
        )
        return invitation, member

    # ----- organization workspaces ---------------------------------------

    async def create_workspace(self, ctx: OrgContext, actor: User, name: str, description: str | None,
                               visibility: str, request: Request | None = None) -> Workspace:
        if visibility not in ("private", "organization"):
            raise ValidationAppError("visibility must be 'private' or 'organization'")
        from app.repositories.workspace_repository import WorkspaceRepository

        workspace = await WorkspaceRepository(self._session).create(
            owner_id=actor.id, name=name, description=description
        )
        workspace.organization_id = ctx.org.id
        workspace.visibility = visibility
        await self._session.flush()
        if visibility == "organization":
            await self._materialise_workspace(workspace)
        await self.audit.record(
            "org.workspace_created", actor_user_id=actor.id, organization_id=ctx.org.id,
            resource_type="workspace", resource_id=workspace.id, details={"visibility": visibility}, request=request,
        )
        return workspace

    async def set_workspace_visibility(self, ctx: OrgContext, actor: User, workspace_id: int, visibility: str,
                                       request: Request | None = None) -> Workspace:
        workspace = await self._org_workspace(ctx, workspace_id)
        if visibility not in ("private", "organization"):
            raise ValidationAppError("visibility must be 'private' or 'organization'")
        if workspace.owner_id != actor.id and not outranks(ctx.role, "developer"):
            raise AuthorizationError("Only the workspace owner or an organization admin can change visibility")
        workspace.visibility = visibility
        await self._session.flush()
        if visibility == "organization":
            await self._materialise_workspace(workspace)
        else:  # back to explicit members: keep the owner and org admins only
            keep = [workspace.owner_id, *await self.members.list_user_ids_with_role(ctx.org.id, ("owner", "admin"))]
            project_ids = select(Project.id).where(Project.workspace_id == workspace.id)
            await self._session.execute(delete(ProjectMember).where(
                ProjectMember.project_id.in_(project_ids), ProjectMember.user_id.notin_(keep)))
            await self._session.execute(delete(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.user_id.notin_(keep)))
        await self.audit.record(
            "org.workspace_visibility_changed", actor_user_id=actor.id, organization_id=ctx.org.id,
            resource_type="workspace", resource_id=workspace.id, details={"visibility": visibility}, request=request,
        )
        return workspace

    async def list_workspaces(self, ctx: OrgContext, actor: User) -> list[Workspace]:
        from app.repositories.org_scope import org_visible

        rows = await self._session.execute(
            select(Workspace)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(
                Workspace.organization_id == ctx.org.id, WorkspaceMember.user_id == actor.id,
                org_visible(Workspace.organization_id, actor.id),
            ).order_by(Workspace.id)
        )
        return list(rows.scalars().all())

    async def create_project(self, ctx: OrgContext, actor: User, workspace_id: int, name: str,
                             description: str | None, request: Request | None = None) -> Project:
        workspace = await self._org_workspace(ctx, workspace_id)
        if await self._session.scalar(
            select(WorkspaceMember.id).where(
                WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.user_id == actor.id
            )
        ) is None:
            raise NotFoundError("Workspace not found")
        from app.repositories.workspace_repository import ProjectRepository

        project = await ProjectRepository(self._session).create(
            workspace_id=workspace.id, owner_id=actor.id, name=name, description=description
        )
        if workspace.visibility == "organization":
            await self._materialise_project(workspace, project)
        await self.audit.record(
            "org.project_created", actor_user_id=actor.id, organization_id=ctx.org.id,
            resource_type="project", resource_id=project.id, request=request,
        )
        return project

    async def _org_workspace(self, ctx: OrgContext, workspace_id: int) -> Workspace:
        workspace = await self._session.get(Workspace, workspace_id, populate_existing=True)
        if workspace is None or workspace.organization_id != ctx.org.id:
            raise NotFoundError("Workspace not found")
        return workspace

    # ----- materialisation of org membership into workspace/project rows --

    async def _ensure_member_rows(self, workspace_id: int, user_id: int, org_role: str) -> None:
        ws_role = WORKSPACE_ROLE_FOR[org_role]
        pr_role = PROJECT_ROLE_FOR[org_role]
        existing = await self._session.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
        )
        if existing is None:
            self._session.add(WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=ws_role))
        elif existing.role != "owner":
            existing.role = ws_role
        project_ids = list((await self._session.execute(
            select(Project.id).where(Project.workspace_id == workspace_id))).scalars().all())
        for project_id in project_ids:
            pm = await self._session.scalar(
                select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id))
            if pm is None:
                self._session.add(ProjectMember(project_id=project_id, user_id=user_id, role=pr_role))
            elif pm.role != "owner":
                pm.role = pr_role
        await self._session.flush()

    async def _materialise_workspace(self, workspace: Workspace) -> None:
        for user_id, role in await self.members.all_user_ids(workspace.organization_id):
            await self._ensure_member_rows(workspace.id, user_id, role)

    async def _materialise_project(self, workspace: Workspace, project: Project) -> None:
        for user_id, role in await self.members.all_user_ids(workspace.organization_id):
            if user_id == project.owner_id:
                continue
            self._session.add(ProjectMember(project_id=project.id, user_id=user_id, role=PROJECT_ROLE_FOR[role]))
        await self._session.flush()

    async def _resync_member(self, org_id: int, user_id: int, role: str) -> None:
        """Apply a (new or changed) org role to every org-visible workspace."""
        ids = list((await self._session.execute(
            select(Workspace.id).where(Workspace.organization_id == org_id, Workspace.visibility == "organization")
        )).scalars().all())
        for workspace_id in ids:
            await self._ensure_member_rows(workspace_id, user_id, role)
        # Explicit (private) workspaces keep their own roster, but a role
        # change still caps the member's project role (e.g. demotion to viewer).
        if role == "viewer":
            project_ids = select(Project.id).join(Workspace, Workspace.id == Project.workspace_id).where(
                Workspace.organization_id == org_id)
            await self._session.execute(
                update(ProjectMember).where(
                    ProjectMember.user_id == user_id, ProjectMember.project_id.in_(project_ids),
                    ProjectMember.role != "owner").values(role="viewer"))
