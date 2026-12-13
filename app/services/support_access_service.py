"""Consent-based, time-limited support access (super admin -> one user).

Lifecycle: ``pending`` (requested by a super administrator, with a
reason) -> ``approved`` by the user (clock starts: ``expires_at`` =
approval + duration) or ``denied``; an approved grant can be ``revoked``
by the user or the requester at any time. Expiry is computed from
``expires_at`` on every check, so access ends exactly on time without a
background job.

What an active grant allows: read-only listing of the user's
conversations and their messages. Nothing else -- no password hash, MFA
secret, API key, provider credential, integration secret or file
download is reachable through this service. Every request, decision,
revocation and every content view is written to the audit log, and the
user is notified of the request and can see each grant's history.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, ConflictError, NotFoundError, ValidationAppError
from app.domain.conversations.models import Conversation, Message
from app.domain.platform.models import SupportAccessGrant
from app.domain.users.models import User
from app.services.audit_service import AuditService
from app.services.notification_service import NotificationService

MAX_OPEN_REQUESTS_PER_USER = 3
MESSAGE_PAGE_LIMIT = 200


def _now() -> datetime:
    return datetime.now(timezone.utc)


def effective_status(grant: SupportAccessGrant, now: datetime | None = None) -> str:
    if grant.status == "approved" and grant.expires_at is not None and grant.expires_at <= (now or _now()):
        return "expired"
    return grant.status


def grant_view(grant: SupportAccessGrant, requester: str | None = None) -> dict:
    return {
        "id": grant.id,
        "user_id": grant.user_id,
        "requested_by": grant.requested_by,
        "requested_by_username": requester,
        "reason": grant.reason,
        "duration_minutes": grant.duration_minutes,
        "status": effective_status(grant),
        "decided_at": grant.decided_at,
        "expires_at": grant.expires_at,
        "created_at": grant.created_at,
    }


class SupportAccessService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._audit = AuditService(session)

    async def _with_requesters(self, grants: list[SupportAccessGrant]) -> list[dict]:
        ids = {g.requested_by for g in grants if g.requested_by}
        names = {}
        if ids:
            rows = await self._session.execute(select(User.id, User.username).where(User.id.in_(ids)))
            names = dict(rows.all())
        return [grant_view(g, names.get(g.requested_by)) for g in grants]

    # ----- super administrator side ------------------------------------------

    async def request(
        self, admin: User, user_id: int, reason: str, duration_minutes: int, request: Request
    ) -> dict:
        reason = reason.strip()
        if len(reason) < 10:
            raise ValidationAppError("Give a specific reason (at least 10 characters); the user will see it")
        target = await self._session.get(User, user_id)
        if target is None or target.deleted_at is not None:
            raise NotFoundError("User not found")
        if target.id == admin.id:
            raise ValidationAppError("Support access to your own account is not needed")
        open_count = (
            await self._session.execute(
                select(func.count()).select_from(SupportAccessGrant).where(
                    SupportAccessGrant.user_id == user_id, SupportAccessGrant.status == "pending"
                )
            )
        ).scalar_one()
        if open_count >= MAX_OPEN_REQUESTS_PER_USER:
            raise ConflictError("This user already has pending support access requests")
        grant = SupportAccessGrant(
            user_id=user_id, requested_by=admin.id, reason=reason, duration_minutes=duration_minutes
        )
        self._session.add(grant)
        await self._session.flush()
        await self._audit.record(
            "superadmin.support_access.request", actor_user_id=admin.id, resource_type="support_access_grant",
            resource_id=grant.id, details={"user_id": user_id, "duration_minutes": duration_minutes, "reason": reason},
            request=request,
        )
        await NotificationService(self._session).notify(
            user_id, kind="support_access.requested", title="Support access requested",
            body=f"A platform administrator asks to view your conversations for {duration_minutes} minutes. "
            f"Reason: {reason}. Nothing is visible until you approve it in Settings.",
            resource_type="support_access_grant", resource_id=grant.id,
        )
        await self._session.refresh(grant)
        return grant_view(grant, admin.username)

    async def list_for_admin(self, user_id: int | None = None, limit: int = 100) -> list[dict]:
        stmt = select(SupportAccessGrant).order_by(SupportAccessGrant.id.desc()).limit(limit)
        if user_id is not None:
            stmt = stmt.where(SupportAccessGrant.user_id == user_id)
        return await self._with_requesters(list((await self._session.execute(stmt)).scalars()))

    async def _active_grant(self, admin: User, grant_id: int) -> SupportAccessGrant:
        grant = await self._session.get(SupportAccessGrant, grant_id)
        if grant is None:
            raise NotFoundError("Support access grant not found")
        status = effective_status(grant)
        if grant.requested_by != admin.id or status != "approved":
            await self._audit.record(
                "superadmin.support_access.view", actor_user_id=admin.id, outcome="denied",
                resource_type="support_access_grant", resource_id=grant_id, details={"status": status},
            )
            await self._session.commit()
            raise AuthorizationError("No active, approved support access for this grant")
        return grant

    async def list_conversations(self, admin: User, grant_id: int, request: Request) -> list[dict]:
        grant = await self._active_grant(admin, grant_id)
        rows = (
            await self._session.execute(
                select(Conversation.id, Conversation.title, Conversation.created_at)
                .where(Conversation.user_id == grant.user_id)
                .order_by(Conversation.id.desc())
                .limit(100)
            )
        ).all()
        await self._audit.record(
            "superadmin.support_access.view", actor_user_id=admin.id, resource_type="support_access_grant",
            resource_id=grant.id, details={"user_id": grant.user_id, "view": "conversations"}, request=request,
        )
        return [{"id": r.id, "title": r.title, "created_at": r.created_at} for r in rows]

    async def conversation_messages(
        self, admin: User, grant_id: int, conversation_id: int, request: Request
    ) -> list[dict]:
        grant = await self._active_grant(admin, grant_id)
        conversation = await self._session.get(Conversation, conversation_id)
        # Ownership is checked against the grant's user: a grant for one
        # user never opens another user's conversation.
        if conversation is None or conversation.user_id != grant.user_id:
            raise NotFoundError("Conversation not found")
        rows = (
            await self._session.execute(
                select(Message.id, Message.role, Message.content, Message.status, Message.created_at)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at, Message.id)
                .limit(MESSAGE_PAGE_LIMIT)
            )
        ).all()
        await self._audit.record(
            "superadmin.support_access.view", actor_user_id=admin.id, resource_type="conversation",
            resource_id=conversation_id, details={"user_id": grant.user_id, "grant_id": grant.id}, request=request,
        )
        return [dict(r._mapping) for r in rows]

    async def admin_revoke(self, admin: User, grant_id: int, request: Request) -> dict:
        grant = await self._session.get(SupportAccessGrant, grant_id)
        if grant is None:
            raise NotFoundError("Support access grant not found")
        if grant.status not in ("pending", "approved"):
            raise ConflictError("This grant is no longer open")
        grant.status, grant.decided_at = "revoked", _now()
        await self._audit.record(
            "superadmin.support_access.revoke", actor_user_id=admin.id, resource_type="support_access_grant",
            resource_id=grant.id, details={"user_id": grant.user_id}, request=request,
        )
        return grant_view(grant)

    # ----- user side ------------------------------------------------------------

    async def list_for_user(self, user_id: int) -> list[dict]:
        stmt = (
            select(SupportAccessGrant)
            .where(SupportAccessGrant.user_id == user_id)
            .order_by(SupportAccessGrant.id.desc())
            .limit(50)
        )
        return await self._with_requesters(list((await self._session.execute(stmt)).scalars()))

    async def decide(self, user: User, grant_id: int, decision: str, request: Request) -> dict:
        grant = await self._session.get(SupportAccessGrant, grant_id)
        # Another user's grant is indistinguishable from a missing one.
        if grant is None or grant.user_id != user.id:
            raise NotFoundError("Support access request not found")
        status = effective_status(grant)
        if decision in ("approve", "deny") and status != "pending":
            raise ConflictError("This request has already been answered")
        if decision == "revoke" and status not in ("pending", "approved"):
            raise ConflictError("This access is not active")
        now = _now()
        if decision == "approve":
            grant.status, grant.expires_at = "approved", now + timedelta(minutes=grant.duration_minutes)
        else:
            grant.status = "denied" if decision == "deny" else "revoked"
        grant.decided_at = now
        await self._audit.record(
            f"support_access.{decision}", actor_user_id=user.id, resource_type="support_access_grant",
            resource_id=grant.id, details={"requested_by": grant.requested_by}, request=request,
        )
        if grant.requested_by:
            await NotificationService(self._session).notify(
                grant.requested_by, kind=f"support_access.{grant.status}",
                title=f"Support access {grant.status}",
                body=f"User #{user.id} {grant.status} support access request #{grant.id}.",
                resource_type="support_access_grant", resource_id=grant.id,
            )
        return grant_view(grant)
