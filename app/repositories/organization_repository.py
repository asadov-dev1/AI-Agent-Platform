from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Numeric, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Conversation, Execution
from app.domain.organizations.models import (
    Organization, OrganizationInvitation, OrganizationMember, OrganizationPolicyEntry,
    OrganizationQuota, OrganizationShare, OrganizationSsoConfig, SsoIdentity, UserMfa,
)
from app.domain.usages.models import UsageRecord
from app.domain.users.models import User
from app.domain.workspaces.models import Project, ProjectMember, Workspace, WorkspaceMember


class OrganizationRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(self, name: str, slug: str, owner_id: int) -> Organization:
        org = Organization(name=name, slug=slug, owner_id=owner_id)
        self._session.add(org)
        await self._session.flush()
        self._session.add(OrganizationMember(organization_id=org.id, user_id=owner_id, role="owner"))
        await self._session.flush()
        return org

    async def get(self, org_id: int, *, for_update: bool = False) -> Organization | None:
        statement = select(Organization).where(Organization.id == org_id)
        if for_update:
            statement = statement.with_for_update()
        return (await self._session.execute(
            statement.execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def get_by_slug(self, slug: str) -> Organization | None:
        return (await self._session.execute(
            select(Organization).where(Organization.slug == slug)
        )).scalar_one_or_none()

    async def list_for_user(self, user_id: int) -> list[tuple[Organization, str]]:
        rows = await self._session.execute(
            select(Organization, OrganizationMember.role)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user_id, Organization.status != "deleted")
            .order_by(Organization.id)
        )
        return [(o, r) for o, r in rows.all()]

    async def user_orgs_requiring_mfa(self, user_id: int) -> list[int]:
        rows = await self._session.execute(
            select(Organization.id)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(
                OrganizationMember.user_id == user_id,
                Organization.status == "active",
                Organization.require_mfa.is_(True),
            )
        )
        return list(rows.scalars().all())

    async def min_session_age_hours(self, user_id: int) -> int | None:
        row = await self._session.execute(
            select(func.min(Organization.session_max_age_hours))
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user_id, Organization.status == "active")
        )
        return row.scalar_one()


class OrganizationMemberRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, org_id: int, user_id: int) -> OrganizationMember | None:
        return (await self._session.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org_id, OrganizationMember.user_id == user_id
            ).execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def add(self, org_id: int, user_id: int, role: str) -> OrganizationMember:
        member = OrganizationMember(organization_id=org_id, user_id=user_id, role=role)
        self._session.add(member)
        await self._session.flush()
        return member

    async def remove(self, org_id: int, user_id: int) -> bool:
        result = await self._session.execute(
            delete(OrganizationMember).where(
                OrganizationMember.organization_id == org_id, OrganizationMember.user_id == user_id
            )
        )
        return result.rowcount > 0

    async def list_page(
        self, org_id: int, after_id: int | None, limit: int
    ) -> list[tuple[OrganizationMember, str]]:
        statement = (
            select(OrganizationMember, User.username)
            .join(User, User.id == OrganizationMember.user_id)
            .where(OrganizationMember.organization_id == org_id)
        )
        if after_id is not None:
            statement = statement.where(OrganizationMember.id > after_id)
        rows = await self._session.execute(statement.order_by(OrganizationMember.id).limit(limit))
        return [(m, n) for m, n in rows.all()]

    async def all_user_ids(self, org_id: int) -> list[tuple[int, str]]:
        rows = await self._session.execute(
            select(OrganizationMember.user_id, OrganizationMember.role).where(
                OrganizationMember.organization_id == org_id
            )
        )
        return [(u, r) for u, r in rows.all()]

    async def count(self, org_id: int) -> int:
        return int((await self._session.execute(
            select(func.count(OrganizationMember.id)).where(OrganizationMember.organization_id == org_id)
        )).scalar_one())

    async def list_user_ids_with_role(self, org_id: int, roles: tuple[str, ...]) -> list[int]:
        rows = await self._session.execute(
            select(OrganizationMember.user_id).where(
                OrganizationMember.organization_id == org_id, OrganizationMember.role.in_(roles)
            )
        )
        return list(rows.scalars().all())


class InvitationRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(self, **fields) -> OrganizationInvitation:
        invitation = OrganizationInvitation(**fields)
        self._session.add(invitation)
        await self._session.flush()
        return invitation

    async def get(self, invitation_id: int, *, for_update: bool = False) -> OrganizationInvitation | None:
        statement = select(OrganizationInvitation).where(OrganizationInvitation.id == invitation_id)
        if for_update:
            statement = statement.with_for_update()
        return (await self._session.execute(statement.execution_options(populate_existing=True))).scalar_one_or_none()

    async def get_pending(self, org_id: int, invitee_user_id: int) -> OrganizationInvitation | None:
        return (await self._session.execute(
            select(OrganizationInvitation).where(
                OrganizationInvitation.organization_id == org_id,
                OrganizationInvitation.invitee_user_id == invitee_user_id,
                OrganizationInvitation.status == "pending",
            )
        )).scalar_one_or_none()

    async def list_for_org(self, org_id: int, limit: int = 100) -> list[tuple[OrganizationInvitation, str]]:
        rows = await self._session.execute(
            select(OrganizationInvitation, User.username)
            .join(User, User.id == OrganizationInvitation.invitee_user_id)
            .where(OrganizationInvitation.organization_id == org_id)
            .order_by(OrganizationInvitation.id.desc()).limit(limit)
        )
        return [(i, n) for i, n in rows.all()]

    async def list_pending_for_user(self, user_id: int) -> list[tuple[OrganizationInvitation, str]]:
        rows = await self._session.execute(
            select(OrganizationInvitation, Organization.name)
            .join(Organization, Organization.id == OrganizationInvitation.organization_id)
            .where(
                OrganizationInvitation.invitee_user_id == user_id,
                OrganizationInvitation.status == "pending",
                OrganizationInvitation.expires_at > datetime.now(timezone.utc),
                Organization.status == "active",
            ).order_by(OrganizationInvitation.id.desc())
        )
        return [(i, n) for i, n in rows.all()]


class PolicyRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def subjects(self, org_id: int, kind: str) -> list[str]:
        rows = await self._session.execute(
            select(OrganizationPolicyEntry.subject).where(
                OrganizationPolicyEntry.organization_id == org_id, OrganizationPolicyEntry.kind == kind
            ).order_by(OrganizationPolicyEntry.subject)
        )
        return list(rows.scalars().all())

    async def replace(self, org_id: int, kind: str, subjects: list[str]) -> None:
        await self._session.execute(
            delete(OrganizationPolicyEntry).where(
                OrganizationPolicyEntry.organization_id == org_id, OrganizationPolicyEntry.kind == kind
            )
        )
        for subject in dict.fromkeys(subjects):
            self._session.add(OrganizationPolicyEntry(organization_id=org_id, kind=kind, subject=subject))
        await self._session.flush()


class OrganizationQuotaRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, org_id: int) -> OrganizationQuota | None:
        return await self._session.get(OrganizationQuota, org_id, populate_existing=True)

    async def upsert(self, org_id: int, updated_by: int | None, **limits) -> OrganizationQuota:
        await self._session.execute(
            pg_insert(OrganizationQuota)
            .values(organization_id=org_id, updated_by=updated_by, **limits)
            .on_conflict_do_update(
                index_elements=["organization_id"],
                set_={**limits, "updated_by": updated_by, "updated_at": func.now()},
            )
        )
        await self._session.flush()
        return await self.get(org_id)

    # Org-scoped usage = activity in conversations whose project sits in
    # one of the organization's workspaces. Personal usage is never counted.
    def _org_conversations(self, org_id: int):
        return (
            select(Conversation.id)
            .join(Project, Project.id == Conversation.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(Workspace.organization_id == org_id)
        )

    async def usage_since(self, org_id: int, since: datetime, user_id: int | None = None) -> tuple[int, Decimal]:
        statement = select(
            func.coalesce(func.sum(UsageRecord.total_tokens), 0),
            func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
        ).where(
            UsageRecord.conversation_id.in_(self._org_conversations(org_id)),
            UsageRecord.created_at >= since,
        )
        if user_id is not None:
            statement = statement.where(UsageRecord.user_id == user_id)
        tokens, cost = (await self._session.execute(statement)).one()
        return int(tokens), Decimal(cost)

    async def messages_since(self, org_id: int, since: datetime, user_id: int | None = None) -> int:
        statement = select(func.count(Execution.id)).where(
            Execution.conversation_id.in_(self._org_conversations(org_id)), Execution.created_at >= since
        )
        if user_id is not None:
            statement = statement.where(Execution.user_id == user_id)
        return int((await self._session.execute(statement)).scalar_one())

    async def per_member_usage(self, org_id: int, since: datetime) -> list[dict]:
        rows = await self._session.execute(
            select(
                UsageRecord.user_id, User.username,
                func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
                func.count(UsageRecord.id),
            )
            .join(User, User.id == UsageRecord.user_id)
            .where(
                UsageRecord.conversation_id.in_(self._org_conversations(org_id)),
                UsageRecord.created_at >= since,
            )
            .group_by(UsageRecord.user_id, User.username)
            .order_by(func.sum(UsageRecord.total_tokens).desc())
        )
        return [
            {"user_id": u, "username": n, "tokens": int(t), "cost_usd": Decimal(c), "requests": int(r)}
            for u, n, t, c, r in rows.all()
        ]

    async def daily_usage(self, org_id: int, since: datetime) -> list[dict]:
        day = func.date_trunc("day", UsageRecord.created_at)
        rows = await self._session.execute(
            select(
                day, func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
                func.count(UsageRecord.id),
            )
            .where(
                UsageRecord.conversation_id.in_(self._org_conversations(org_id)),
                UsageRecord.created_at >= since,
            )
            .group_by(day).order_by(day)
        )
        return [
            {"day": d, "tokens": int(t), "cost_usd": Decimal(c), "requests": int(r)} for d, t, c, r in rows.all()
        ]


class ShareRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, org_id: int, resource_type: str, resource_id: int, shared_by: int) -> OrganizationShare:
        row = (await self._session.execute(
            pg_insert(OrganizationShare)
            .values(organization_id=org_id, resource_type=resource_type, resource_id=resource_id, shared_by=shared_by)
            .on_conflict_do_nothing(constraint="uq_org_shares_resource")
            .returning(OrganizationShare)
        )).scalar_one_or_none()
        if row is None:
            row = await self.get(org_id, resource_type, resource_id)
        return row

    async def get(self, org_id: int, resource_type: str, resource_id: int) -> OrganizationShare | None:
        return (await self._session.execute(
            select(OrganizationShare).where(
                OrganizationShare.organization_id == org_id,
                OrganizationShare.resource_type == resource_type,
                OrganizationShare.resource_id == resource_id,
            ).execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def remove(self, org_id: int, resource_type: str, resource_id: int) -> bool:
        result = await self._session.execute(
            delete(OrganizationShare).where(
                OrganizationShare.organization_id == org_id,
                OrganizationShare.resource_type == resource_type,
                OrganizationShare.resource_id == resource_id,
            )
        )
        return result.rowcount > 0

    async def remove_by_sharer(self, org_id: int, user_id: int) -> None:
        await self._session.execute(
            delete(OrganizationShare).where(
                OrganizationShare.organization_id == org_id, OrganizationShare.shared_by == user_id
            )
        )

    async def list_for_org(self, org_id: int, resource_type: str | None = None) -> list[OrganizationShare]:
        statement = select(OrganizationShare).where(OrganizationShare.organization_id == org_id)
        if resource_type:
            statement = statement.where(OrganizationShare.resource_type == resource_type)
        return list((await self._session.execute(statement.order_by(OrganizationShare.id))).scalars().all())

    async def visible_ids(self, user_id: int, resource_type: str) -> list[int]:
        """Ids of ``resource_type`` shared into any ACTIVE org the user belongs to."""
        rows = await self._session.execute(
            select(OrganizationShare.resource_id)
            .join(OrganizationMember, OrganizationMember.organization_id == OrganizationShare.organization_id)
            .join(Organization, Organization.id == OrganizationShare.organization_id)
            .where(
                OrganizationMember.user_id == user_id,
                Organization.status == "active",
                OrganizationShare.resource_type == resource_type,
                OrganizationShare.shared_by != user_id,
            )
        )
        return list(rows.scalars().all())

    async def org_for_visible(self, user_id: int, resource_type: str, resource_id: int) -> int | None:
        """Org id through which ``user_id`` can see the resource, if any."""
        return (await self._session.execute(
            select(OrganizationShare.organization_id)
            .join(OrganizationMember, OrganizationMember.organization_id == OrganizationShare.organization_id)
            .join(Organization, Organization.id == OrganizationShare.organization_id)
            .where(
                OrganizationMember.user_id == user_id, Organization.status == "active",
                OrganizationShare.resource_type == resource_type,
                OrganizationShare.resource_id == resource_id,
            ).limit(1)
        )).scalar_one_or_none()


class SsoRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_config(self, org_id: int) -> OrganizationSsoConfig | None:
        return await self._session.get(OrganizationSsoConfig, org_id, populate_existing=True)

    async def upsert_config(self, org_id: int, **values) -> OrganizationSsoConfig:
        await self._session.execute(
            pg_insert(OrganizationSsoConfig).values(organization_id=org_id, **values)
            .on_conflict_do_update(
                index_elements=["organization_id"], set_={**values, "updated_at": func.now()}
            )
        )
        await self._session.flush()
        return await self.get_config(org_id)

    async def delete_config(self, org_id: int) -> None:
        await self._session.execute(
            delete(OrganizationSsoConfig).where(OrganizationSsoConfig.organization_id == org_id)
        )

    async def get_identity(self, org_id: int, subject: str) -> SsoIdentity | None:
        return (await self._session.execute(
            select(SsoIdentity).where(SsoIdentity.organization_id == org_id, SsoIdentity.subject == subject)
        )).scalar_one_or_none()

    async def has_identity(self, org_id: int, user_id: int) -> bool:
        return (await self._session.scalar(
            select(SsoIdentity.id).where(SsoIdentity.organization_id == org_id, SsoIdentity.user_id == user_id)
        )) is not None

    async def add_identity(self, org_id: int, user_id: int, subject: str, email: str | None) -> SsoIdentity:
        identity = SsoIdentity(organization_id=org_id, user_id=user_id, subject=subject, email=email)
        self._session.add(identity)
        await self._session.flush()
        return identity


class MfaRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, user_id: int) -> UserMfa | None:
        return await self._session.get(UserMfa, user_id, populate_existing=True)

    async def upsert_pending(self, user_id: int, secret_encrypted: str) -> UserMfa:
        await self._session.execute(
            pg_insert(UserMfa).values(
                user_id=user_id, secret_encrypted=secret_encrypted, enabled_at=None,
                last_used_step=None, recovery_code_hashes=[],
            ).on_conflict_do_update(
                index_elements=["user_id"],
                set_={"secret_encrypted": secret_encrypted, "enabled_at": None,
                      "last_used_step": None, "recovery_code_hashes": []},
            )
        )
        await self._session.flush()
        return await self.get(user_id)

    async def delete(self, user_id: int) -> None:
        await self._session.execute(delete(UserMfa).where(UserMfa.user_id == user_id))

    async def claim_step(self, user_id: int, step: int) -> bool:
        """Atomically records the TOTP time-step as used. False on replay
        (the same or an older step was already consumed)."""
        result = await self._session.execute(
            update(UserMfa)
            .where(UserMfa.user_id == user_id, (UserMfa.last_used_step.is_(None)) | (UserMfa.last_used_step < step))
            .values(last_used_step=step)
        )
        return result.rowcount == 1
