"""Administrative operations on users, and the system overview.

Every mutating operation writes an audit entry in the same transaction
as the change it describes.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.domain.agents.models import CustomAgent
from app.domain.conversations.models import Conversation, Execution, Outbox
from app.domain.files.models import ProjectFile
from app.domain.jobs.models import BackgroundJob
from app.domain.memory.models import Memory
from app.domain.usages.models import UsageRecord
from app.domain.users.models import User
from app.domain.users.refresh_token_model import RefreshToken
from app.domain.workflows.models import WorkflowRun
from app.repositories.user_repository import UserRepository
from app.services.audit_service import AuditService


class AdminService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._users = UserRepository(session)
        self._audit = AuditService(session)

    async def get_user(self, user_id: int) -> User:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return user

    async def update_user(
        self,
        actor: User,
        user_id: int,
        *,
        role: str | None,
        is_active: bool | None,
        request: Request | None = None,
    ) -> User:
        user = await self.get_user(user_id)
        if user.role == "superadmin" and actor.role != "superadmin":
            # Ordinary administrators cannot demote or disable a super
            # administrator; only the super-admin control center can.
            from app.core.exceptions import AuthorizationError

            raise AuthorizationError("Only a super administrator can change this account")
        changes: dict[str, dict] = {}
        if role is not None and role != user.role:
            changes["role"] = {"from": user.role, "to": role}
        if is_active is not None and is_active != user.is_active:
            changes["is_active"] = {"from": user.is_active, "to": is_active}
        if not changes:
            return user

        # The platform must always keep at least one active administrator,
        # otherwise nobody can administer it again without database access.
        removes_admin = user.role in ("admin", "superadmin") and user.is_active and (
            changes.get("role", {}).get("to") == "user"
            or changes.get("is_active", {}).get("to") is False
        )
        if removes_admin and await self._users.count_active_admins(lock=True) <= 1:
            raise ConflictError("Cannot remove the last active administrator")

        if "role" in changes:
            user.role = role
        if "is_active" in changes:
            user.is_active = is_active
            if not is_active:
                # A disabled account must not be able to mint new access
                # tokens. Already-issued access tokens stop working at once
                # too: get_current_user rejects inactive users.
                await self._session.execute(
                    RefreshToken.__table__.update()
                    .where(
                        RefreshToken.user_id == user.id,
                        RefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=func.now())
                )
        await self._session.flush()
        await self._audit.record(
            "admin.user.update",
            actor_user_id=actor.id,
            resource_type="user",
            resource_id=user.id,
            details={"changes": changes},
            request=request,
        )
        return user

    async def system_overview(self) -> dict:
        """Counts an operator needs at a glance. Every figure is a real
        aggregate over the platform's own tables."""
        session = self._session
        now = datetime.now(timezone.utc)
        day_ago = now - timedelta(hours=24)

        async def scalar(statement):
            return (await session.execute(statement)).scalar_one()

        async def grouped(column, model_id):
            rows = await session.execute(select(column, func.count(model_id)).group_by(column))
            return {key: count for key, count in rows.all()}

        usage_row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                    func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
                ).where(UsageRecord.created_at >= day_ago)
            )
        ).one()
        oldest_pending_outbox = await scalar(
            select(func.min(Outbox.created_at)).where(Outbox.status == "pending")
        )
        return {
            "generated_at": now.isoformat(),
            "users": {
                "total": await scalar(select(func.count(User.id))),
                "active": await scalar(
                    select(func.count(User.id)).where(User.is_active.is_(True))
                ),
                "admins": await scalar(
                    select(func.count(User.id)).where(User.role.in_(("admin", "superadmin")))
                ),
                "new_last_24h": await scalar(
                    select(func.count(User.id)).where(User.created_at >= day_ago)
                ),
            },
            "conversations": {"total": await scalar(select(func.count(Conversation.id)))},
            "executions": {
                "by_status": await grouped(Execution.status, Execution.id),
                "last_24h": await scalar(
                    select(func.count(Execution.id)).where(Execution.created_at >= day_ago)
                ),
            },
            "outbox": {
                "by_status": await grouped(Outbox.status, Outbox.outbox_id),
                "oldest_pending_age_seconds": (
                    None
                    if oldest_pending_outbox is None
                    else max(0.0, (now - oldest_pending_outbox).total_seconds())
                ),
            },
            "jobs": {"by_status": await grouped(BackgroundJob.status, BackgroundJob.id)},
            "workflow_runs": {"by_status": await grouped(WorkflowRun.status, WorkflowRun.id)},
            "files": {
                "total": await scalar(select(func.count(ProjectFile.id))),
                "total_bytes": int(
                    await scalar(select(func.coalesce(func.sum(ProjectFile.size_bytes), 0)))
                ),
            },
            "memories": {"total": await scalar(select(func.count(Memory.id)))},
            "agents": {
                "custom_total": await scalar(select(func.count(CustomAgent.id))),
                "pending_review": await scalar(
                    select(func.count(CustomAgent.id)).where(
                        CustomAgent.review_status == "pending"
                    )
                ),
            },
            "usage_last_24h": {
                "total_tokens": int(usage_row[0]),
                "total_cost_usd": f"{usage_row[1]:.6f}",
            },
        }
