"""Platform role-based access control.

Two layers of authorization exist, and they answer different questions:

* Resource ownership / membership (conversations, projects, files,
  workflows, ...) is enforced by ownership-scoped repository queries.
  Every authenticated user has exactly the access to their own data that
  those queries give them; no permission below is needed for it.
* Platform permissions (this module) gate operations that reach ACROSS
  users: administration, moderation, audit and system-wide metrics.

A role is a named set of permissions. Routes ask for a permission, never
for a role name, so adding a role is a change to this table only.
"""
from enum import Enum


class Permission(str, Enum):
    admin_users_read = "admin:users:read"
    admin_users_write = "admin:users:write"
    admin_quotas_write = "admin:quotas:write"
    admin_audit_read = "admin:audit:read"
    admin_metrics_read = "admin:metrics:read"
    admin_system_read = "admin:system:read"
    admin_agents_moderate = "admin:agents:moderate"
    admin_marketplace_moderate = "admin:marketplace:moderate"
    admin_billing_read = "admin:billing:read"
    admin_billing_write = "admin:billing:write"
    admin_ops_read = "admin:ops:read"
    admin_ops_write = "admin:ops:write"
    # Super-admin control center (/api/v1/super-admin). Never granted to
    # ordinary administrators: platform configuration, account deletion,
    # forced password resets, role grants and job intervention.
    superadmin_access = "superadmin:access"


ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLE_SUPERADMIN = "superadmin"

_SUPERADMIN_ONLY = frozenset({Permission.superadmin_access})

ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    ROLE_USER: frozenset(),
    ROLE_ADMIN: frozenset(Permission) - _SUPERADMIN_ONLY,
    ROLE_SUPERADMIN: frozenset(Permission),
}


def permissions_for_role(role: str) -> frozenset[Permission]:
    """Unknown roles get no permissions (fail closed)."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def role_has_permission(role: str, permission: Permission) -> bool:
    return permission in permissions_for_role(role)


def is_known_role(role: str) -> bool:
    return role in ROLE_PERMISSIONS
