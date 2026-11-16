"""Organization management API (Phase 13).

Every route resolves the caller's membership and checks an
``OrgPermission`` through OrganizationService.authorize -- which also
enforces the organization's MFA requirement. Tenant isolation does not
rest on these checks alone: the repositories gate organization data on
live membership (app/repositories/org_scope.py)."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user, require_permission
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.core.org_permissions import OrgPermission, org_permissions_for_role
from app.database.session import get_db_session
from app.domain.organizations.models import Organization
from app.domain.users.models import User
from app.repositories.audit_repository import AuditLogRepository
from app.schemas.organizations import (
    AuditEntryResponse, InvitationResponse, InviteRequest, MemberResponse, OrgCreateRequest,
    OrgDeleteRequest, OrgProjectCreateRequest, OrgProjectResponse, OrgResponse, OrgUpdateRequest,
    OrgWorkspaceCreateRequest, OrgWorkspaceResponse, OrgWorkspaceVisibilityRequest, OwnershipTransferRequest,
    PolicyResponse, PolicyUpdateRequest, QuotaResponse, QuotaUpdateRequest, RoleChangeRequest,
    SecurityUpdateRequest, ShareRequest, SharedResourceResponse, SsoConfigRequest, SsoConfigResponse,
)
from app.services.entitlement_service import EntitlementService
from app.services.sso_service import SsoService
from app.services.organization_policy_service import OrganizationPolicyService
from app.services.organization_service import OrganizationService
from app.services.organization_share_service import OrganizationShareService

router = APIRouter(prefix="/api/v1/organizations", tags=["organizations"])
admin_router = APIRouter(prefix="/api/v1/admin/organizations", tags=["organizations-admin"])
invitations_router = APIRouter(prefix="/api/v1/organization-invitations", tags=["organizations"])
_settings = get_settings()

P = OrgPermission


def _org_response(org: Organization, role: str) -> OrgResponse:
    return OrgResponse(
        id=org.id, name=org.name, slug=org.slug, status=org.status, owner_id=org.owner_id, role=role,
        permissions=sorted(p.value for p in org_permissions_for_role(role)),
        require_mfa=org.require_mfa, session_max_age_hours=org.session_max_age_hours, created_at=org.created_at,
    )


async def _ctx(session, org_id, user, permission, request):
    return await OrganizationService(session).authorize(org_id, user, permission, request)


# ----- lifecycle ----------------------------------------------------------


@router.post("", response_model=OrgResponse, status_code=status.HTTP_201_CREATED)
async def create_organization(
    payload: OrgCreateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("org_create", 10)),
) -> OrgResponse:
    org = await OrganizationService(session).create(user, payload.name, payload.slug, request)
    response = _org_response(org, "owner")
    await session.commit()
    return response


@router.get("", response_model=list[OrgResponse])
async def list_my_organizations(
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> list[OrgResponse]:
    return [_org_response(o, r) for o, r in await OrganizationService(session).orgs.list_for_user(user.id)]


@router.get("/{org_id}", response_model=OrgResponse)
async def get_organization(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgResponse:
    # Readable even when MFA is not yet enrolled, so the UI can explain why
    # the rest is locked (context(), not authorize()).
    ctx = await OrganizationService(session).context(org_id, user)
    return _org_response(ctx.org, ctx.role)


@router.patch("/{org_id}", response_model=OrgResponse)
async def update_organization(
    org_id: int, payload: OrgUpdateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgResponse:
    ctx = await _ctx(session, org_id, user, P.org_update, request)
    org = await OrganizationService(session).update(ctx, user, payload.model_dump(exclude_unset=True), request)
    response = _org_response(org, ctx.role)
    await session.commit()
    return response


@router.post("/{org_id}/delete", status_code=status.HTTP_204_NO_CONTENT)
async def delete_organization(
    org_id: int, payload: OrgDeleteRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("org_delete", 5)),
) -> Response:
    ctx = await _ctx(session, org_id, user, P.org_delete, request)
    await OrganizationService(session).delete(ctx, user, payload.slug, payload.password, request)
    await session.commit()
    return Response(status_code=204)


@router.post("/{org_id}/ownership-transfer", response_model=OrgResponse)
async def transfer_ownership(
    org_id: int, payload: OwnershipTransferRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("org_transfer", 5)),
) -> OrgResponse:
    ctx = await _ctx(session, org_id, user, P.ownership_transfer, request)
    org = await OrganizationService(session).transfer_ownership(
        ctx, user, payload.new_owner_id, payload.password, request
    )
    response = _org_response(org, "admin")
    await session.commit()
    return response


# ----- members ------------------------------------------------------------


@router.get("/{org_id}/members", response_model=list[MemberResponse])
async def list_members(
    org_id: int, request: Request,
    after_id: int | None = Query(default=None, ge=0), limit: int = Query(default=100, ge=1, le=200),
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[MemberResponse]:
    await _ctx(session, org_id, user, P.members_read, request)
    rows = await OrganizationService(session).members.list_page(org_id, after_id, limit)
    return [MemberResponse(user_id=m.user_id, username=n, role=m.role, joined_at=m.created_at) for m, n in rows]


@router.patch("/{org_id}/members/{user_id}", response_model=MemberResponse)
async def change_member_role(
    org_id: int, user_id: int, payload: RoleChangeRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> MemberResponse:
    ctx = await _ctx(session, org_id, user, P.members_role, request)
    member = await OrganizationService(session).change_role(ctx, user, user_id, payload.role, request)
    username = (await OrganizationService(session).users.get_by_id(user_id)).username
    response = MemberResponse(user_id=member.user_id, username=username, role=member.role, joined_at=member.created_at)
    await session.commit()
    return response


@router.delete("/{org_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    org_id: int, user_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    service = OrganizationService(session)
    if user_id == user.id:  # leaving needs no admin permission
        ctx = await service.context(org_id, user)
    else:
        ctx = await service.authorize(org_id, user, P.members_remove, request)
    await service.remove_member(ctx, user, user_id, request)
    await session.commit()
    return Response(status_code=204)


@router.get("/{org_id}/members-activity")
async def member_activity(
    org_id: int, request: Request, days: int = Query(default=30, ge=1, le=365),
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    await _ctx(session, org_id, user, P.audit_read, request)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    activity = {a: (c, m) for a, c, m in await AuditLogRepository(session).activity_by_actor(org_id, since)}
    usage = {u["user_id"]: u for u in await OrganizationPolicyService(session)._quotas.per_member_usage(org_id, since)}
    members = await OrganizationService(session).members.list_page(org_id, None, 1000)
    return [
        {
            "user_id": m.user_id, "username": n, "role": m.role,
            "audit_events": activity.get(m.user_id, (0, None))[0],
            "last_event_at": activity.get(m.user_id, (0, None))[1],
            "tokens": usage.get(m.user_id, {}).get("tokens", 0),
            "cost_usd": usage.get(m.user_id, {}).get("cost_usd", 0),
            "requests": usage.get(m.user_id, {}).get("requests", 0),
        }
        for m, n in members
    ]


# ----- invitations --------------------------------------------------------


@router.post("/{org_id}/invitations", response_model=InvitationResponse, status_code=status.HTTP_201_CREATED)
async def invite_member(
    org_id: int, payload: InviteRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("org_invite", 30)),
) -> InvitationResponse:
    ctx = await _ctx(session, org_id, user, P.members_invite, request)
    invitation, username = await OrganizationService(session).invite(ctx, user, payload.username, payload.role, request)
    response = InvitationResponse(
        id=invitation.id, organization_id=org_id, organization_name=ctx.org.name,
        invitee_user_id=invitation.invitee_user_id, invitee_username=username, role=invitation.role,
        status=invitation.status, expires_at=invitation.expires_at, created_at=invitation.created_at,
    )
    await session.commit()
    return response


@router.get("/{org_id}/invitations", response_model=list[InvitationResponse])
async def list_org_invitations(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[InvitationResponse]:
    ctx = await _ctx(session, org_id, user, P.members_invite, request)
    rows = await OrganizationService(session).invitations.list_for_org(org_id)
    return [
        InvitationResponse(
            id=i.id, organization_id=org_id, organization_name=ctx.org.name, invitee_user_id=i.invitee_user_id,
            invitee_username=n, role=i.role, status=i.status, expires_at=i.expires_at, created_at=i.created_at,
        ) for i, n in rows
    ]


@router.delete("/{org_id}/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    org_id: int, invitation_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    ctx = await _ctx(session, org_id, user, P.members_invite, request)
    await OrganizationService(session).revoke_invitation(ctx, user, invitation_id, request)
    await session.commit()
    return Response(status_code=204)


@invitations_router.get("", response_model=list[InvitationResponse])
async def my_invitations(
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> list[InvitationResponse]:
    rows = await OrganizationService(session).invitations.list_pending_for_user(user.id)
    return [
        InvitationResponse(
            id=i.id, organization_id=i.organization_id, organization_name=name, invitee_user_id=user.id,
            invitee_username=user.username, role=i.role, status=i.status, expires_at=i.expires_at,
            created_at=i.created_at,
        ) for i, name in rows
    ]


@invitations_router.post("/{invitation_id}/accept", response_model=OrgResponse)
async def accept_invitation(
    invitation_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgResponse:
    service = OrganizationService(session)
    invitation, member = await service.respond(user, invitation_id, True, request)
    org = await service.orgs.get(invitation.organization_id)
    response = _org_response(org, member.role)
    await session.commit()
    return response


@invitations_router.post("/{invitation_id}/decline", status_code=status.HTTP_204_NO_CONTENT)
async def decline_invitation(
    invitation_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    await OrganizationService(session).respond(user, invitation_id, False, request)
    await session.commit()
    return Response(status_code=204)


# ----- workspaces / projects ----------------------------------------------


@router.get("/{org_id}/workspaces", response_model=list[OrgWorkspaceResponse])
async def list_org_workspaces(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[OrgWorkspaceResponse]:
    ctx = await _ctx(session, org_id, user, P.content_read, request)
    return [OrgWorkspaceResponse.model_validate(w) for w in await OrganizationService(session).list_workspaces(ctx, user)]


@router.post("/{org_id}/workspaces", response_model=OrgWorkspaceResponse, status_code=status.HTTP_201_CREATED)
async def create_org_workspace(
    org_id: int, payload: OrgWorkspaceCreateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgWorkspaceResponse:
    ctx = await _ctx(session, org_id, user, P.workspaces_create, request)
    ws = await OrganizationService(session).create_workspace(
        ctx, user, payload.name, payload.description, payload.visibility, request
    )
    response = OrgWorkspaceResponse.model_validate(ws)
    await session.commit()
    return response


@router.patch("/{org_id}/workspaces/{workspace_id}", response_model=OrgWorkspaceResponse)
async def set_org_workspace_visibility(
    org_id: int, workspace_id: int, payload: OrgWorkspaceVisibilityRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgWorkspaceResponse:
    ctx = await _ctx(session, org_id, user, P.workspaces_manage, request)
    ws = await OrganizationService(session).set_workspace_visibility(
        ctx, user, workspace_id, payload.visibility, request
    )
    response = OrgWorkspaceResponse.model_validate(ws)
    await session.commit()
    return response


@router.post(
    "/{org_id}/workspaces/{workspace_id}/projects", response_model=OrgProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_org_project(
    org_id: int, workspace_id: int, payload: OrgProjectCreateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgProjectResponse:
    ctx = await _ctx(session, org_id, user, P.content_write, request)
    project = await OrganizationService(session).create_project(
        ctx, user, workspace_id, payload.name, payload.description, request
    )
    response = OrgProjectResponse.model_validate(project)
    await session.commit()
    return response


# ----- policies, security, quota, usage -----------------------------------


@router.get("/{org_id}/policies", response_model=PolicyResponse)
async def get_policies(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> PolicyResponse:
    # Members see the rules they are subject to; only admins change them.
    ctx = await _ctx(session, org_id, user, P.org_read, request)
    return PolicyResponse(**await OrganizationPolicyService(session).get_policies(ctx.org))


@router.put("/{org_id}/policies", response_model=PolicyResponse)
async def set_policies(
    org_id: int, payload: PolicyUpdateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> PolicyResponse:
    ctx = await _ctx(session, org_id, user, P.policies_manage, request)
    result = await OrganizationPolicyService(session).set_policies(ctx, user.id, payload.model_dump(), request)
    await session.commit()
    return PolicyResponse(**result)


@router.put("/{org_id}/security", response_model=OrgResponse)
async def set_security(
    org_id: int, payload: SecurityUpdateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> OrgResponse:
    ctx = await _ctx(session, org_id, user, P.security_manage, request)
    org = await OrganizationPolicyService(session).set_security(
        ctx, user.id, payload.require_mfa, payload.session_max_age_hours, payload.clear_session_limit, request
    )
    response = _org_response(org, ctx.role)
    await session.commit()
    return response


def _quota_response(status_) -> QuotaResponse:
    return QuotaResponse(**status_.__dict__, exceeded=status_.exceeded())


@router.get("/{org_id}/quota", response_model=QuotaResponse)
async def get_quota(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> QuotaResponse:
    await _ctx(session, org_id, user, P.usage_read, request)
    return _quota_response(await OrganizationPolicyService(session).quota_status(org_id, user.id))


@router.put("/{org_id}/quota", response_model=QuotaResponse)
async def set_quota(
    org_id: int, payload: QuotaUpdateRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> QuotaResponse:
    ctx = await _ctx(session, org_id, user, P.quota_manage, request)
    service = OrganizationPolicyService(session)
    await service.set_quota(ctx, user.id, payload.model_dump(), request)
    response = _quota_response(await service.quota_status(org_id, user.id))
    await session.commit()
    return response


@router.get("/{org_id}/usage")
async def get_usage(
    org_id: int, request: Request, days: int = Query(default=30, ge=1, le=365),
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> dict:
    await _ctx(session, org_id, user, P.usage_read, request)
    return await OrganizationPolicyService(session).usage_summary(org_id, days)


# ----- single sign-on ------------------------------------------------------


@router.get("/{org_id}/sso", response_model=SsoConfigResponse | None)
async def get_sso(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
):
    await _ctx(session, org_id, user, P.sso_manage, request)
    return await SsoService(session).get(org_id)


@router.put("/{org_id}/sso", response_model=SsoConfigResponse)
async def put_sso(
    org_id: int, payload: SsoConfigRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
):
    await _ctx(session, org_id, user, P.sso_manage, request)
    await EntitlementService(session).ensure_org_feature(org_id, "sso")
    result = await SsoService(session).configure(org_id, user.id, payload.model_dump(), request)
    await session.commit()
    return result


@router.delete("/{org_id}/sso", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sso(
    org_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    await _ctx(session, org_id, user, P.sso_manage, request)
    await SsoService(session).remove(org_id, user.id, request)
    await session.commit()
    return Response(status_code=204)


# ----- audit --------------------------------------------------------------


@router.get("/{org_id}/audit", response_model=list[AuditEntryResponse])
async def org_audit(
    org_id: int, request: Request,
    before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=200),
    actor_user_id: int | None = Query(default=None, ge=1), action: str | None = Query(default=None, max_length=64),
    outcome: str | None = Query(default=None, pattern="^(success|failure|denied)$"),
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[AuditEntryResponse]:
    await _ctx(session, org_id, user, P.audit_read, request)
    await EntitlementService(session).ensure_org_feature(org_id, "audit_export")
    rows = await AuditLogRepository(session).list_page(
        before_id=before_id, limit=limit, actor_user_id=actor_user_id, action=action, outcome=outcome,
        organization_id=org_id,
    )
    return [AuditEntryResponse.model_validate(r) for r in rows]


# ----- shared resources ---------------------------------------------------


@router.post("/{org_id}/shared", response_model=SharedResourceResponse, status_code=status.HTTP_201_CREATED)
async def share_resource(
    org_id: int, payload: ShareRequest, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> SharedResourceResponse:
    ctx = await _ctx(session, org_id, user, P.resources_share, request)
    service = OrganizationShareService(session)
    await service.share(ctx, user.id, payload.resource_type, payload.resource_id, request)
    items = [i for i in await service.list_shared(ctx, payload.resource_type) if i["resource_id"] == payload.resource_id]
    await session.commit()
    return SharedResourceResponse(**items[0])


@router.get("/{org_id}/shared/{resource_type}", response_model=list[SharedResourceResponse])
async def list_shared(
    org_id: int, resource_type: str, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[SharedResourceResponse]:
    ctx = await _ctx(session, org_id, user, P.content_read, request)
    return [SharedResourceResponse(**i) for i in await OrganizationShareService(session).list_shared(ctx, resource_type)]


@router.delete("/{org_id}/shared/{resource_type}/{resource_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unshare_resource(
    org_id: int, resource_type: str, resource_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    ctx = await _ctx(session, org_id, user, P.resources_share, request)
    await OrganizationShareService(session).unshare(ctx, user.id, resource_type, resource_id, request)
    await session.commit()
    return Response(status_code=204)


@router.post("/{org_id}/shared/workflow/{workflow_id}/clone", status_code=status.HTTP_201_CREATED)
async def clone_shared_workflow(
    org_id: int, workflow_id: int, request: Request,
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> dict:
    ctx = await _ctx(session, org_id, user, P.developer_tools, request)
    copy = await OrganizationShareService(session).clone_workflow(ctx, user.id, workflow_id, request)
    result = {"workflow_id": copy.id, "name": copy.name}
    await session.commit()
    return result


# ----- platform administration ----------------------------------------------


@admin_router.post("/{org_id}/{action}", status_code=status.HTTP_204_NO_CONTENT)
async def admin_set_org_status(
    org_id: int, action: str, request: Request,
    admin: User = Depends(require_permission(Permission.admin_users_write)),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Platform administrators suspend or reinstate an organization (all
    member access stops while suspended; data is retained)."""
    if action not in ("suspend", "reinstate"):
        raise NotFoundError("Unknown action")
    await OrganizationService(session).set_status(
        org_id, "suspended" if action == "suspend" else "active", admin, request
    )
    await session.commit()
    return Response(status_code=204)
