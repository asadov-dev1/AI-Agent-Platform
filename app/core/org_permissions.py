"""Organization-scoped role-based access control.

Separate from the platform RBAC in app/core/permissions.py: that module
gates operations reaching across ALL users (platform admins); this one
answers "what may this member do INSIDE one organization". Routes ask
for a permission, never a role name, so a role change is a change to
this table only. Unknown roles get nothing (fail closed).
"""
from enum import Enum


class OrgPermission(str, Enum):
    org_read = "org:read"
    org_update = "org:update"
    org_delete = "org:delete"
    ownership_transfer = "org:ownership:transfer"
    members_read = "org:members:read"
    members_invite = "org:members:invite"
    members_remove = "org:members:remove"
    members_role = "org:members:role"
    content_read = "org:content:read"
    content_write = "org:content:write"
    workspaces_create = "org:workspaces:create"
    workspaces_manage = "org:workspaces:manage"
    resources_share = "org:resources:share"
    resources_manage = "org:resources:manage"  # unshare other members' resources
    developer_tools = "org:developer:tools"    # agents / workflows / integrations authoring
    policies_manage = "org:policies:manage"
    quota_manage = "org:quota:manage"
    usage_read = "org:usage:read"
    audit_read = "org:audit:read"
    sso_manage = "org:sso:manage"
    security_manage = "org:security:manage"
    billing_read = "org:billing:read"
    billing_manage = "org:billing:manage"


ORG_ROLES = ("owner", "admin", "developer", "member", "viewer")
# Lower number = more privileged.
ROLE_RANK = {"owner": 0, "admin": 1, "developer": 2, "member": 3, "viewer": 4}

_VIEWER = frozenset({
    OrgPermission.org_read, OrgPermission.members_read, OrgPermission.content_read,
})
_MEMBER = _VIEWER | frozenset({
    OrgPermission.content_write, OrgPermission.workspaces_create, OrgPermission.resources_share,
})
_DEVELOPER = _MEMBER | frozenset({OrgPermission.developer_tools})
_ADMIN = frozenset(OrgPermission) - frozenset({
    OrgPermission.org_delete, OrgPermission.ownership_transfer,
})

ORG_ROLE_PERMISSIONS: dict[str, frozenset[OrgPermission]] = {
    "viewer": _VIEWER,
    "member": _MEMBER,
    "developer": _DEVELOPER,
    "admin": _ADMIN,
    "owner": frozenset(OrgPermission),
}

# Role mapping onto the existing per-workspace / per-project roles, used
# when org members are materialised into shared workspaces.
WORKSPACE_ROLE_FOR = {"owner": "admin", "admin": "admin", "developer": "member", "member": "member", "viewer": "member"}
PROJECT_ROLE_FOR = {"owner": "admin", "admin": "admin", "developer": "member", "member": "member", "viewer": "viewer"}


def org_permissions_for_role(role: str) -> frozenset[OrgPermission]:
    return ORG_ROLE_PERMISSIONS.get(role, frozenset())


def org_role_has(role: str, permission: OrgPermission) -> bool:
    return permission in org_permissions_for_role(role)


def is_org_role(role: str) -> bool:
    return role in ROLE_RANK


def outranks(actor_role: str, target_role: str) -> bool:
    """True when ``actor_role`` is strictly more privileged than ``target_role``."""
    return ROLE_RANK.get(actor_role, 99) < ROLE_RANK.get(target_role, -1)
