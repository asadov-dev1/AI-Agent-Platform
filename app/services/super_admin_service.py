"""Super-admin control center operations.

Every mutation records an audit entry (actor, target, before/after,
request id via AuditService) in the same transaction as the change; the
route commits. Destructive operations are soft and reversible (suspend,
soft delete), refuse to act on the caller's own account, and refuse to
remove the last active super administrator. Secrets are never returned:
API keys appear by prefix only and password hashes never leave here.
"""
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthorizationError, ConflictError, NotFoundError, ValidationAppError
from app.core.security import hash_password_async
from app.domain.audit.models import AuditLog
from app.domain.billing.models import MarketplacePurchase, Payment, Subscription
from app.domain.conversations.models import Execution, Outbox
from app.domain.developer.models import ApiKey
from app.domain.jobs.models import BackgroundJob
from app.domain.marketplace.models import Listing, Publisher
from app.domain.organizations.models import Organization, OrganizationMember
from app.domain.platform.models import ContactMessage
from app.domain.users.models import User
from app.domain.users.refresh_token_model import RefreshToken
from app.domain.workflows.models import Workflow
from app.domain.workspaces.models import Project
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.services.admin_service import AdminService
from app.services.audit_service import AuditService

ROLES = ("user", "admin", "superadmin")


def _user_summary(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
        "must_change_password": user.must_change_password,
        "deleted_at": user.deleted_at,
        "created_at": user.created_at,
    }


class SuperAdminService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._users = UserRepository(session)
        self._audit = AuditService(session)

    async def _scalar(self, statement):
        return (await self._session.execute(statement)).scalar_one()

    async def _grouped(self, column, count_column) -> dict:
        rows = await self._session.execute(select(column, func.count(count_column)).group_by(column))
        return {str(key): int(count) for key, count in rows.all()}

    # ----- dashboard --------------------------------------------------------

    async def dashboard(self) -> dict:
        overview = await AdminService(self._session).system_overview()
        month_ago = datetime.now(timezone.utc) - timedelta(days=30)
        revenue = await self._scalar(
            select(func.coalesce(func.sum(Payment.amount_cents - Payment.amount_refunded_cents), 0)).where(
                Payment.status.in_(("succeeded", "partially_refunded")), Payment.created_at >= month_ago
            )
        )
        marketplace_revenue = await self._scalar(
            select(func.coalesce(func.sum(MarketplacePurchase.amount_cents), 0)).where(
                MarketplacePurchase.status == "completed", MarketplacePurchase.created_at >= month_ago
            )
        )
        overview["platform"] = {
            "organizations": await self._grouped(Organization.status, Organization.id),
            "projects": await self._scalar(select(func.count(Project.id))),
            "workflows": await self._scalar(select(func.count(Workflow.id))),
            "marketplace_listings": await self._grouped(Listing.status, Listing.id),
            "publishers": await self._scalar(select(func.count(Publisher.id))),
            "subscriptions": await self._grouped(Subscription.status, Subscription.id),
            "users_suspended": await self._scalar(
                select(func.count(User.id)).where(User.is_active.is_(False), User.deleted_at.is_(None))
            ),
            "users_deleted": await self._scalar(select(func.count(User.id)).where(User.deleted_at.is_not(None))),
            "contact_new": await self._scalar(
                select(func.count(ContactMessage.id)).where(ContactMessage.status == "new")
            ),
        }
        overview["revenue_last_30d"] = {
            "subscription_net_cents": int(revenue),
            "marketplace_gross_cents": int(marketplace_revenue),
        }
        overview["recent_security_events"] = [
            {
                "id": e.id, "action": e.action, "outcome": e.outcome,
                "actor_user_id": e.actor_user_id, "created_at": e.created_at,
            }
            for e in (
                await self._session.execute(
                    select(AuditLog)
                    .where(or_(AuditLog.outcome != "success", AuditLog.action.like("superadmin.%")))
                    .order_by(AuditLog.id.desc())
                    .limit(15)
                )
            ).scalars()
        ]
        return overview

    # ----- users ------------------------------------------------------------

    async def list_users(self, *, search: str | None, status: str | None, role: str | None,
                         before_id: int | None, limit: int) -> list[dict]:
        statement = select(User)
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(User.username.ilike(f"%{escaped}%", escape="\\"))
        if status == "active":
            statement = statement.where(User.is_active.is_(True), User.deleted_at.is_(None))
        elif status == "suspended":
            statement = statement.where(User.is_active.is_(False), User.deleted_at.is_(None))
        elif status == "deleted":
            statement = statement.where(User.deleted_at.is_not(None))
        if role:
            statement = statement.where(User.role == role)
        if before_id:
            statement = statement.where(User.id < before_id)
        rows = await self._session.execute(statement.order_by(User.id.desc()).limit(limit))
        return [_user_summary(u) for u in rows.scalars()]

    async def _get(self, user_id: int, *, lock: bool = False) -> User:
        statement = select(User).where(User.id == user_id)
        if lock:
            statement = statement.with_for_update()
        user = (await self._session.execute(statement)).scalar_one_or_none()
        if user is None:
            raise NotFoundError("User not found")
        return user

    async def user_detail(self, user_id: int) -> dict:
        user = await self._get(user_id)
        keys = (
            await self._session.execute(
                select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.id.desc()).limit(50)
            )
        ).scalars().all()
        memberships = (
            await self._session.execute(
                select(Organization.id, Organization.name, Organization.status, OrganizationMember.role)
                .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
                .where(OrganizationMember.user_id == user_id)
            )
        ).all()
        recent = (
            await self._session.execute(
                select(AuditLog).where(AuditLog.actor_user_id == user_id).order_by(AuditLog.id.desc()).limit(20)
            )
        ).scalars().all()
        sessions = await RefreshTokenRepository(self._session).list_sessions(user_id)
        from app.domain.usages.models import UsageRecord

        month_ago = datetime.now(timezone.utc) - timedelta(days=30)
        tokens_30d = await self._scalar(
            select(func.coalesce(func.sum(UsageRecord.total_tokens), 0)).where(
                UsageRecord.user_id == user_id, UsageRecord.created_at >= month_ago
            )
        )
        executions_30d = await self._scalar(
            select(func.count(Execution.id)).where(Execution.user_id == user_id, Execution.created_at >= month_ago)
        )
        from app.services.mfa_service import MfaService

        return {
            **_user_summary(user),
            "mfa_enabled": await MfaService(self._session).is_enabled(user_id),
            "active_sessions": len(sessions),
            "api_keys": [
                {
                    "id": k.id, "name": k.name, "prefix": k.key_prefix, "scopes": k.scopes,
                    "revoked": k.revoked_at is not None, "expires_at": k.expires_at,
                    "last_used_at": k.last_used_at,
                }
                for k in keys
            ],
            "organizations": [
                {"id": oid, "name": name, "status": st, "role": role} for oid, name, st, role in memberships
            ],
            "usage_30d": {"total_tokens": int(tokens_30d), "executions": int(executions_30d)},
            "recent_activity": [
                {"id": e.id, "action": e.action, "outcome": e.outcome, "created_at": e.created_at}
                for e in recent
            ],
        }

    def _not_self(self, actor: User, user: User) -> None:
        if actor.id == user.id:
            raise ConflictError("You cannot perform this action on your own account")

    async def _guard_last_superadmin(self, user: User) -> None:
        if user.role != "superadmin" or not user.is_active:
            return
        await self._session.execute(
            select(User.id).where(User.role == "superadmin", User.is_active.is_(True)).with_for_update()
        )
        remaining = await self._scalar(
            select(func.count(User.id)).where(User.role == "superadmin", User.is_active.is_(True))
        )
        if remaining <= 1:
            raise ConflictError("Cannot remove the last active super administrator")

    async def _end_sessions(self, user_id: int) -> int:
        """Revokes every refresh session and cuts their access tokens off
        immediately (Redis session-revocation list)."""
        families = [
            row[0]
            for row in (
                await self._session.execute(
                    select(RefreshToken.token_family_id)
                    .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
                    .distinct()
                )
            ).all()
        ]
        await RefreshTokenRepository(self._session).revoke_all_for_user(user_id)
        if families:
            from app.cache import token_revocation

            try:
                await token_revocation.revoke_sessions(families, get_settings().jwt_expire_minutes * 60)
            except Exception:  # noqa: BLE001 - DB revocation stands; access tokens lapse naturally
                from app.core.logging import get_logger

                get_logger(__name__).warning("session_revocation_cache_unavailable", extra={"user_id": user_id})
        return len(families)

    async def _record(self, action: str, actor: User, user_id: int, details: dict, request: Request | None):
        await self._audit.record(
            f"superadmin.{action}", actor_user_id=actor.id, resource_type="user",
            resource_id=user_id, details=details, request=request,
        )

    async def set_active(self, actor: User, user_id: int, active: bool, reason: str, request: Request) -> dict:
        user = await self._get(user_id, lock=True)
        self._not_self(actor, user)
        if user.deleted_at is not None and active:
            raise ConflictError("Restore the deleted account instead")
        if user.is_active == active:
            return _user_summary(user)
        if not active:
            await self._guard_last_superadmin(user)
        before = user.is_active
        user.is_active = active
        ended = 0 if active else await self._end_sessions(user.id)
        await self._record(
            "user.reactivate" if active else "user.suspend", actor, user.id,
            {"before": {"is_active": before}, "after": {"is_active": active}, "reason": reason, "sessions_ended": ended},
            request,
        )
        return _user_summary(user)

    async def soft_delete(self, actor: User, user_id: int, confirm_username: str, reason: str, request: Request) -> dict:
        user = await self._get(user_id, lock=True)
        self._not_self(actor, user)
        if confirm_username != user.username:
            raise ValidationAppError("Type the account's username exactly to confirm deletion")
        if user.deleted_at is not None:
            return _user_summary(user)
        await self._guard_last_superadmin(user)
        before = {"is_active": user.is_active, "deleted_at": None}
        user.is_active = False
        user.deleted_at = datetime.now(timezone.utc)
        ended = await self._end_sessions(user.id)
        revoked = await self._revoke_keys(user.id)
        await self._record(
            "user.delete", actor, user.id,
            {"before": before, "after": {"is_active": False, "deleted_at": user.deleted_at.isoformat()},
             "reason": reason, "sessions_ended": ended, "api_keys_revoked": revoked, "soft": True},
            request,
        )
        return _user_summary(user)

    async def restore(self, actor: User, user_id: int, request: Request) -> dict:
        user = await self._get(user_id, lock=True)
        if user.deleted_at is None:
            return _user_summary(user)
        before = user.deleted_at.isoformat()
        user.deleted_at = None
        user.is_active = True
        # Credentials may have been compromised while deleted.
        user.must_change_password = True
        await self._record(
            "user.restore", actor, user.id,
            {"before": {"deleted_at": before, "is_active": False},
             "after": {"deleted_at": None, "is_active": True, "must_change_password": True}},
            request,
        )
        return _user_summary(user)

    async def revoke_sessions(self, actor: User, user_id: int, request: Request) -> dict:
        user = await self._get(user_id)
        ended = await self._end_sessions(user.id)
        await self._record("user.revoke_sessions", actor, user.id, {"sessions_ended": ended}, request)
        return {"sessions_ended": ended}

    async def _revoke_keys(self, user_id: int) -> int:
        result = await self._session.execute(
            update(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        return result.rowcount or 0

    async def revoke_api_keys(self, actor: User, user_id: int, request: Request) -> dict:
        user = await self._get(user_id)
        revoked = await self._revoke_keys(user.id)
        await self._record("user.revoke_api_keys", actor, user.id, {"api_keys_revoked": revoked}, request)
        return {"api_keys_revoked": revoked}

    async def force_password_reset(self, actor: User, user_id: int, request: Request) -> dict:
        """Sets a random one-time temporary password, returned to the
        caller exactly once (never stored in plaintext or audited), ends
        all sessions and requires the user to choose a new password at
        the next sign-in."""
        user = await self._get(user_id, lock=True)
        self._not_self(actor, user)
        temporary = secrets.token_urlsafe(18)
        user.password_hash = await hash_password_async(temporary)
        user.must_change_password = True
        ended = await self._end_sessions(user.id)
        await self._record(
            "user.force_password_reset", actor, user.id,
            {"after": {"must_change_password": True}, "sessions_ended": ended}, request,
        )
        return {"temporary_password": temporary, "sessions_ended": ended}

    async def set_role(self, actor: User, user_id: int, role: str, request: Request) -> dict:
        if role not in ROLES:
            raise ValidationAppError("Unknown role")
        user = await self._get(user_id, lock=True)
        self._not_self(actor, user)
        if user.role == role:
            return _user_summary(user)
        if user.role == "superadmin":
            await self._guard_last_superadmin(user)
        before = user.role
        user.role = role
        await self._record("user.role", actor, user.id, {"before": {"role": before}, "after": {"role": role}}, request)
        return _user_summary(user)

    # ----- organizations ------------------------------------------------------

    async def list_organizations(self, *, search: str | None, status: str | None, limit: int) -> list[dict]:
        members = (
            select(OrganizationMember.organization_id, func.count(OrganizationMember.id).label("n"))
            .group_by(OrganizationMember.organization_id)
            .subquery()
        )
        statement = (
            select(Organization, func.coalesce(members.c.n, 0), User.username)
            .outerjoin(members, members.c.organization_id == Organization.id)
            .join(User, User.id == Organization.owner_id)
        )
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(
                or_(Organization.name.ilike(f"%{escaped}%", escape="\\"), Organization.slug.ilike(f"%{escaped}%", escape="\\"))
            )
        if status:
            statement = statement.where(Organization.status == status)
        rows = await self._session.execute(statement.order_by(Organization.id.desc()).limit(limit))
        return [
            {
                "id": org.id, "name": org.name, "slug": org.slug, "status": org.status,
                "owner_id": org.owner_id, "owner_username": owner, "members": int(count),
                "require_mfa": org.require_mfa, "created_at": org.created_at, "deleted_at": org.deleted_at,
            }
            for org, count, owner in rows.all()
        ]

    # ----- jobs and executions ---------------------------------------------

    async def list_jobs(self, *, status: str | None, job_type: str | None, limit: int) -> list[dict]:
        statement = select(BackgroundJob)
        if status:
            statement = statement.where(BackgroundJob.status == status)
        if job_type:
            statement = statement.where(BackgroundJob.job_type == job_type)
        rows = await self._session.execute(statement.order_by(BackgroundJob.id.desc()).limit(limit))
        return [
            {
                "id": j.id, "job_type": j.job_type, "status": j.status, "user_id": j.user_id,
                "attempts": j.attempts, "error": (j.error or "")[:500] or None,
                "created_at": j.created_at, "started_at": j.started_at, "completed_at": j.completed_at,
            }
            for j in rows.scalars()
        ]

    async def cancel_job(self, actor: User, job_id: int, request: Request) -> dict:
        from app.repositories.job_repository import JobRepository

        job = await JobRepository(self._session).get(job_id)
        if job is None:
            raise NotFoundError("Job not found")
        before = job.status
        if not await JobRepository(self._session).cancel(job_id):
            raise ConflictError("Only queued or running jobs can be cancelled")
        await self._audit.record(
            "superadmin.job.cancel", actor_user_id=actor.id, resource_type="background_job",
            resource_id=job_id, details={"before": {"status": before}, "after": {"status": "cancelled"}},
            request=request,
        )
        return {"id": job_id, "status": "cancelled"}

    async def retry_job(self, actor: User, job_id: int, request: Request) -> dict:
        """failed/cancelled -> queued with a fresh outbox dispatch record,
        in this transaction (same delivery guarantee as enqueue)."""
        before = (
            await self._session.execute(select(BackgroundJob.status).where(BackgroundJob.id == job_id))
        ).scalar_one_or_none()
        if before is None:
            raise NotFoundError("Job not found")
        result = await self._session.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id, BackgroundJob.status.in_(("failed", "cancelled")))
            .values(status="queued", error=None, completed_at=None, heartbeat_at=None, attempts=0)
        )
        if result.rowcount != 1:
            raise ConflictError("Only failed or cancelled jobs can be retried")
        await self._session.execute(delete(Outbox).where(Outbox.job_id == job_id))
        await OutboxRepository(self._session).add(task_type="job", payload={"job_id": job_id}, job_id=job_id)
        await self._audit.record(
            "superadmin.job.retry", actor_user_id=actor.id, resource_type="background_job",
            resource_id=job_id, details={"before": {"status": before}, "after": {"status": "queued"}},
            request=request,
        )
        return {"id": job_id, "status": "queued"}

    async def list_executions(self, *, status: str | None, limit: int) -> list[dict]:
        statement = select(Execution)
        if status:
            statement = statement.where(Execution.status == status)
        rows = await self._session.execute(statement.order_by(Execution.created_at.desc()).limit(limit))
        return [
            {
                "id": e.id, "conversation_id": e.conversation_id, "user_id": e.user_id, "status": e.status,
                "agent": e.selected_agent_id, "model": e.selected_model, "created_at": e.created_at,
                "completed_at": e.completed_at, "recovery_count": e.recovery_count,
            }
            for e in rows.scalars()
        ]

    # ----- audit --------------------------------------------------------------

    async def search_audit(self, *, action: str | None, actor_user_id: int | None, resource_type: str | None,
                           resource_id: str | None, outcome: str | None, request_id: str | None,
                           since: datetime | None, before_id: int | None, limit: int) -> list[AuditLog]:
        conditions = []
        if action:
            escaped = action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(AuditLog.action.like(f"{escaped}%", escape="\\"))
        if actor_user_id:
            conditions.append(AuditLog.actor_user_id == actor_user_id)
        if resource_type:
            conditions.append(AuditLog.resource_type == resource_type)
        if resource_id:
            conditions.append(AuditLog.resource_id == resource_id)
        if outcome:
            conditions.append(AuditLog.outcome == outcome)
        if request_id:
            conditions.append(AuditLog.request_id == request_id)
        if since:
            conditions.append(AuditLog.created_at >= since)
        if before_id:
            conditions.append(AuditLog.id < before_id)
        statement = select(AuditLog)
        if conditions:
            statement = statement.where(and_(*conditions))
        return list((await self._session.execute(statement.order_by(AuditLog.id.desc()).limit(limit))).scalars())

    # ----- contact inbox ------------------------------------------------------

    async def list_contact(self, *, status: str | None, limit: int) -> list[ContactMessage]:
        statement = select(ContactMessage)
        if status:
            statement = statement.where(ContactMessage.status == status)
        return list((await self._session.execute(statement.order_by(ContactMessage.id.desc()).limit(limit))).scalars())

    async def set_contact_status(self, actor: User, message_id: int, status: str, request: Request) -> ContactMessage:
        message = await self._session.get(ContactMessage, message_id)
        if message is None:
            raise NotFoundError("Message not found")
        before = message.status
        message.status = status
        message.handled_by = actor.id
        await self._audit.record(
            "superadmin.contact.status", actor_user_id=actor.id, resource_type="contact_message",
            resource_id=message_id, details={"before": {"status": before}, "after": {"status": status}},
            request=request,
        )
        return message


def require_superadmin_role(user: User) -> None:
    """Defence in depth next to the permission check."""
    if user.role != "superadmin":
        raise AuthorizationError("Super administrator access required")
