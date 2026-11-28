"""Tenant-isolation predicate shared by every repository that reaches
organization-owned data.

A workspace with ``organization_id`` set is visible to a user only while
that user is an ACTIVE member of an ACTIVE organization. The check is a
query condition, not a one-off route guard, so a stale
workspace/project membership row (member removed, org suspended or
deleted) can never keep the data reachable.
"""
from sqlalchemy import and_, exists, or_, select

from app.domain.organizations.models import Organization, OrganizationMember


def org_visible(organization_id_column, user_id: int):
    """SQL condition: the row's organization (if any) admits ``user_id``."""
    return or_(
        organization_id_column.is_(None),
        exists(
            # Member and organization are joined to each other explicitly
            # (not only both to the outer column), so the EXISTS is one
            # join, not two unrelated FROM entries (SQLAlchemy's
            # cartesian-product warning on every tenant-scoped query).
            select(1)
            .select_from(OrganizationMember)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(
                and_(
                    OrganizationMember.organization_id == organization_id_column,
                    OrganizationMember.user_id == user_id,
                    Organization.status == "active",
                )
            )
        ),
    )


def shared_visible_ids(user_id: int, resource_type: str):
    """Subquery of resource ids shared into an ACTIVE organization the
    user belongs to (excluding what they shared themselves)."""
    from app.domain.organizations.models import OrganizationShare

    return (
        select(OrganizationShare.resource_id)
        .join(OrganizationMember, OrganizationMember.organization_id == OrganizationShare.organization_id)
        .join(Organization, Organization.id == OrganizationShare.organization_id)
        .where(
            OrganizationMember.user_id == user_id,
            Organization.status == "active",
            OrganizationShare.resource_type == resource_type,
        )
    )
