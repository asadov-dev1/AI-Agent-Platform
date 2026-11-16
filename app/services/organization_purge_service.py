"""Resumable purge of a deleted organization's data.

Lifecycle: ``OrganizationService.delete`` flips the organization to
``deleted`` (access ends at once) and stamps ``deleted_at``. After the
retention window (``org_purge_retention_days``) the sweep below removes what
the organization OWNS -- its workspaces and projects with every file blob,
shares, SSO configuration, invitations, policy entries, quota and
memberships -- in small committed batches.

What is deliberately kept:
* the organization row (a tombstone) and its audit trail -- ``audit_logs``
  references it with ON DELETE RESTRICT and audit data is a retention
  requirement; a final ``org.purged`` entry is appended;
* data owned by individual members (their conversations, memories, goals,
  knowledge, personal workspaces, accounts). Conversations that sat in an
  org project simply lose the project link (FK SET NULL).

Every step is idempotent and commits on its own, so a crash or restart
resumes where it stopped; ``purged_at`` is only set once nothing is left.
Blobs are deleted AFTER their row commits: a crash can leave an unreferenced
blob (logged), never a row that points at missing bytes.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.files.models import ProjectFile
from app.domain.organizations.models import (
    Organization, OrganizationInvitation, OrganizationMember, OrganizationPolicyEntry, OrganizationQuota,
    OrganizationShare, OrganizationSsoConfig, SsoIdentity,
)
from app.domain.workspaces.models import Project, Workspace
from app.services.audit_service import AuditService
from app.services.file_storage import FileStorage, FileStorageError, get_file_storage

logger = get_logger(__name__)

FILE_BATCH = 200


async def revoke_org_credentials(session: AsyncSession, org_id: int) -> None:
    """Sensitive, no-longer-usable configuration goes at deletion time, not
    after the retention window."""
    await session.execute(delete(OrganizationSsoConfig).where(OrganizationSsoConfig.organization_id == org_id))
    await session.execute(delete(SsoIdentity).where(SsoIdentity.organization_id == org_id))
    await session.execute(delete(OrganizationInvitation).where(OrganizationInvitation.organization_id == org_id))
    await session.execute(delete(OrganizationShare).where(OrganizationShare.organization_id == org_id))


class OrganizationPurgeService:
    def __init__(self, storage: FileStorage | None = None):
        self._storage = storage

    def _store(self) -> FileStorage:
        if self._storage is None:
            self._storage = get_file_storage()
        return self._storage

    async def purge(self, org_id: int) -> bool:
        """Runs every step; True when the purge finished (or was already done)."""
        async with new_worker_session_context() as session:
            org = await session.get(Organization, org_id)
            if org is None or org.status != "deleted":
                return False  # never purge an organization that is not deleted
            if org.purged_at is not None:
                return True
        await self._purge_files(org_id)
        await self._purge_workspaces(org_id)
        async with new_worker_session_context() as session:
            org = (await session.execute(
                select(Organization).where(Organization.id == org_id).with_for_update()
            )).scalar_one()
            if org.status != "deleted":
                return False
            await revoke_org_credentials(session, org_id)
            for model in (OrganizationPolicyEntry, OrganizationQuota, OrganizationMember):
                await session.execute(delete(model).where(model.organization_id == org_id))
            org.purged_at = datetime.now(timezone.utc)
            await AuditService(session).record(
                "org.purged", organization_id=org_id, resource_type="organization", resource_id=org_id,
            )
            await session.commit()
        logger.info("organization_purged", extra={"organization_id": org_id})
        return True

    async def _purge_files(self, org_id: int) -> None:
        while True:
            async with new_worker_session_context() as session:
                rows = (await session.execute(
                    select(ProjectFile.id, ProjectFile.storage_key)
                    .join(Project, Project.id == ProjectFile.project_id)
                    .join(Workspace, Workspace.id == Project.workspace_id)
                    .where(Workspace.organization_id == org_id)
                    .order_by(ProjectFile.id).limit(FILE_BATCH)
                )).all()
                if not rows:
                    return
                await session.execute(delete(ProjectFile).where(ProjectFile.id.in_([i for i, _ in rows])))
                await session.commit()
            for _, key in rows:
                try:
                    await self._store().delete(key)
                except FileStorageError:
                    logger.error("file_storage_orphan_blob", extra={"storage_key": key})

    async def _purge_workspaces(self, org_id: int) -> None:
        while True:
            async with new_worker_session_context() as session:
                workspace = (await session.execute(
                    select(Workspace).where(Workspace.organization_id == org_id).order_by(Workspace.id).limit(1)
                )).scalar_one_or_none()
                if workspace is None:
                    return
                await session.delete(workspace)  # cascades to projects and memberships
                await session.commit()


async def run_due_purges(retention_days: int, batch: int = 10) -> int:
    """Scheduled sweep: purges deleted organizations whose retention elapsed
    (including ones a previous run left half-done)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    async with new_worker_session_context() as session:
        ids = list((await session.execute(
            select(Organization.id).where(
                Organization.status == "deleted", Organization.purged_at.is_(None),
                Organization.deleted_at <= cutoff,
            ).order_by(Organization.deleted_at).limit(batch)
        )).scalars())
    done = 0
    for org_id in ids:
        try:
            done += 1 if await OrganizationPurgeService().purge(org_id) else 0
        except Exception:  # one organization failing must not stop the rest; it retries next sweep
            logger.exception("organization_purge_failed", extra={"organization_id": org_id})
    return done
