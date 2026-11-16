"""Device registration/management and the cross-device sync feed."""
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.devices.models import SYNC_RESOURCES, SyncTombstone
from app.domain.conversations.models import Conversation, Message
from app.domain.files.models import ProjectFile
from app.domain.memory.models import Memory
from app.domain.notifications.models import Notification
from app.domain.proactive.models import ProactiveGoal
from app.domain.users.models import User
from app.domain.workflows.models import Workflow
from app.repositories.device_repository import DeviceRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.schemas.devices import DeviceRegisterRequest, DeviceResponse, SyncItem, SyncResponse, SyncTombstoneItem
from app.services.audit_service import AuditService
from app.services.push_service import push_enabled
from app.core.config import get_settings

router = APIRouter(prefix="/api/v1/devices", tags=["devices"])
sync_router = APIRouter(prefix="/api/v1/sync", tags=["sync"])

DeviceIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


@router.get("/push-config")
async def push_config(current_user: User = Depends(get_current_user)) -> dict:
    """The public VAPID key a browser needs to subscribe. Never the private key."""
    return {"enabled": push_enabled(), "vapid_public_key": get_settings().vapid_public_key if push_enabled() else None}


@router.post("", response_model=DeviceResponse)
async def register_device(
    payload: DeviceRegisterRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeviceResponse:
    """Idempotent per (user, device_uid): re-registering refreshes the
    record, push credentials and last-seen time."""
    token = payload.push_token if payload.push_provider != "none" else None
    device = await DeviceRepository(session).upsert(
        current_user.id,
        payload.device_uid,
        name=payload.name,
        platform=payload.platform,
        app_version=payload.app_version,
        push_provider=payload.push_provider if token else "none",
        push_token=token,
    )
    await AuditService(session).record(
        "device.register", actor_user_id=current_user.id,
        resource_type="device", resource_id=device.id, request=request,
    )
    await session.commit()
    return DeviceResponse.model_validate(device)


@router.get("", response_model=list[DeviceResponse])
async def list_devices(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[DeviceResponse]:
    return [DeviceResponse.model_validate(d) for d in await DeviceRepository(session).list_active(current_user.id)]


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_device(
    device_id: DeviceIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    repo = DeviceRepository(session)
    device = await repo.get(current_user.id, device_id)
    if device is None:
        raise NotFoundError("Device not found")
    await repo.revoke(device)
    # The device's refresh session ends with it: it can no longer mint access tokens.
    await RefreshTokenRepository(session).revoke_for_device(current_user.id, device.id)
    await AuditService(session).record(
        "device.revoke", actor_user_id=current_user.id,
        resource_type="device", resource_id=device.id, request=request,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _items(rows) -> list[SyncItem]:
    return [SyncItem(id=r[0], title=(r[1] or "")[:120], at=r[2]) for r in rows]


@sync_router.get("/changes", response_model=SyncResponse)
async def sync_changes(
    since: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SyncResponse:
    """Everything the caller owns that was created/changed after ``since``
    (omit for the latest ``limit`` per kind). Clients store ``server_time``
    and pass it as the next ``since``. Entries are summaries; fetch the
    resource through its normal endpoint. Deletions are not reported, so
    clients should reconcile with the list endpoints on full refresh.

    ``deleted`` lists, per resource kind, ids removed after ``since``
    (including memories that were superseded/archived). It is empty on a
    first sync (no ``since``: the client loads full lists anyway). If
    ``since`` is older than the retention window ``resync_required`` is
    true and the client must reload rather than apply the delta."""
    uid = current_user.id
    server_time = datetime.now(timezone.utc)
    s = since.astimezone(timezone.utc) if since and since.tzinfo else (since.replace(tzinfo=timezone.utc) if since else None)

    async def run(stmt, ts_col):
        if s is not None:
            stmt = stmt.where(ts_col > s)
        rows = (await session.execute(stmt.order_by(ts_col.desc()).limit(limit + 1))).all()
        return rows

    convo_ts = func.coalesce(
        select(func.max(Message.updated_at)).where(Message.conversation_id == Conversation.id).scalar_subquery(),
        Conversation.created_at,
    )
    convo_rows = await run(
        select(Conversation.id, Conversation.title, convo_ts.label("at")).where(Conversation.user_id == uid),
        convo_ts,
    )
    mem_rows = await run(
        select(Memory.id, Memory.content, Memory.updated_at).where(Memory.user_id == uid, Memory.status == "active"),
        Memory.updated_at,
    )
    file_rows = await run(
        select(ProjectFile.id, ProjectFile.filename, ProjectFile.created_at).where(ProjectFile.user_id == uid),
        ProjectFile.created_at,
    )
    wf_rows = await run(
        select(Workflow.id, Workflow.name, Workflow.updated_at).where(Workflow.owner_id == uid),
        Workflow.updated_at,
    )
    goal_rows = await run(
        select(ProactiveGoal.id, ProactiveGoal.title, ProactiveGoal.updated_at).where(ProactiveGoal.owner_id == uid),
        ProactiveGoal.updated_at,
    )
    note_rows = await run(
        select(Notification.id, Notification.title, Notification.created_at).where(Notification.user_id == uid),
        Notification.created_at,
    )
    deleted: dict[str, list[SyncTombstoneItem]] = {kind: [] for kind in SYNC_RESOURCES}
    resync_required = False
    tomb_overflow = False
    if s is not None:
        window = timedelta(days=get_settings().sync_tombstone_retention_days)
        resync_required = s < server_time - window
        tombs = (await session.execute(
            select(SyncTombstone.resource, SyncTombstone.resource_id, SyncTombstone.deleted_at)
            .where(SyncTombstone.user_id == uid, SyncTombstone.deleted_at > s)
            .order_by(SyncTombstone.deleted_at.desc(), SyncTombstone.id.desc())
            .limit(limit * len(SYNC_RESOURCES) + 1)
        )).all()
        tomb_overflow = len(tombs) > limit * len(SYNC_RESOURCES)
        for kind, rid, at in tombs[: limit * len(SYNC_RESOURCES)]:
            deleted[kind].append(SyncTombstoneItem(id=rid, at=at))
    groups = [convo_rows, mem_rows, file_rows, wf_rows, goal_rows, note_rows]
    has_more = any(len(g) > limit for g in groups) or tomb_overflow
    c, m, f, w, g, n = (_items(r[:limit]) for r in groups)
    return SyncResponse(
        server_time=server_time, has_more=has_more,
        conversations=c, memories=m, files=f, workflows=w, goals=g, notifications=n,
        deleted=deleted, resync_required=resync_required,
    )
