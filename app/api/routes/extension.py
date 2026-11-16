"""Browser-extension API.

Three tiers, deliberately separated:

* unauthenticated device-pairing endpoints (rate limited, return only
  codes; the key is minted on the first poll after the user approved);
* interactive-login endpoints (approve a pairing, manage connections,
  permissions, revocation, activity) -- outside the API-key surface, so
  the extension's own credential can never change its permissions;
* extension endpoints (status, actions, tasks) callable with the scoped
  key issued by pairing.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import AuthorizationError
from app.database.session import get_db_session
from app.domain.approvals.models import ApprovalStatus, ToolApproval
from app.domain.developer.models import ApiKey
from app.domain.extension.models import ExtensionConnection
from app.domain.users.models import User
from app.repositories.research_repository import ResearchRepository
from app.repositories.workspace_repository import ProjectRepository
from app.schemas.extension import (
    ActivityEntry, ConnectionResponse, ConnectionUpdate, ExtensionActionRequest, ExtensionActionResult,
    ExtensionStatus, PairingDecision, PairingInfo, PairingPoll, PairingStart, PairingStarted, PairingStatus,
    ProjectRef, TaskFeed, TaskItem,
)
from app.services.audit_service import client_ip
from app.services.autonomy_service import AutonomyService, progress_of
from app.services.extension_action_service import ExtensionActionService
from app.services.extension_service import PAIRING_TTL_SECONDS, POLL_INTERVAL_SECONDS, ExtensionService, key_status_of

router = APIRouter(prefix="/api/v1/extension", tags=["extension"])
_settings = get_settings()
ConnectionIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
UserCodePath = Annotated[str, Path(min_length=8, max_length=12, pattern=r"^[A-Za-z0-9-]+$")]


async def _connection_view(session: AsyncSession, c: ExtensionConnection) -> ConnectionResponse:
    key = await session.get(ApiKey, c.api_key_id) if c.api_key_id else None
    return ConnectionResponse(
        id=c.id, browser=c.browser, device_name=c.device_name, extension_version=c.extension_version,
        permissions=c.permissions or {}, domain_rules=c.domain_rules or {}, status=key_status_of(c, key),
        action_count=c.action_count, last_used_at=c.last_used_at, created_at=c.created_at,
        revoked_at=c.revoked_at, key_expires_at=key.expires_at if key else None,
    )


# --- tier 1: unauthenticated pairing ---------------------------------------
@router.post(
    "/pairing", response_model=PairingStarted, status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limiter("extension_pairing", 10))],
)
async def start_pairing(
    payload: PairingStart, request: Request, session: AsyncSession = Depends(get_db_session)
) -> PairingStarted:
    device_code, user_code, _ = await ExtensionService(session, _settings).start_pairing(
        payload.browser, payload.device_name, payload.extension_version, request
    )
    await session.commit()
    return PairingStarted(
        device_code=device_code, user_code=user_code, verification_path="/extension/connect",
        expires_in=PAIRING_TTL_SECONDS, interval=POLL_INTERVAL_SECONDS,
    )


@router.post(
    "/pairing/token", response_model=PairingStatus, response_model_exclude_none=True,
    dependencies=[Depends(rate_limiter("extension_pairing_poll", 60))],
)
async def poll_pairing(
    payload: PairingPoll, request: Request, response: Response, session: AsyncSession = Depends(get_db_session)
) -> PairingStatus:
    result = await ExtensionService(session, _settings).redeem(payload.device_code, request)
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return PairingStatus(**result)


# --- tier 2: interactive login ---------------------------------------------
@router.get(
    "/pairing/{user_code}", response_model=PairingInfo,
    dependencies=[Depends(rate_limiter("extension_pairing_lookup", 20))],
)
async def describe_pairing(
    user_code: UserCodePath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PairingInfo:
    p = await ExtensionService(session, _settings).describe_pairing(user_code)
    return PairingInfo(
        browser=p.browser, device_name=p.device_name, extension_version=p.extension_version,
        expires_at=p.expires_at, requested_from_ip=p.request_ip,
    )


@router.post(
    "/pairing/{user_code}/decision", response_model=PairingStatus,
    dependencies=[Depends(rate_limiter("extension_pairing_decide", 20))],
)
async def decide_pairing(
    user_code: UserCodePath, payload: PairingDecision, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> PairingStatus:
    p = await ExtensionService(session, _settings).decide_pairing(
        current_user.id, user_code, payload.approve, payload.actions, payload.page_content, request
    )
    result = PairingStatus(status=p.status)  # type: ignore[arg-type]
    await session.commit()
    return result


@router.get("/connections", response_model=list[ConnectionResponse])
async def list_connections(
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> list[ConnectionResponse]:
    rows = await ExtensionService(session, _settings).list_for_user(current_user.id)
    return [await _connection_view(session, c) for c in rows]


@router.patch("/connections/{connection_id}", response_model=ConnectionResponse)
async def update_connection(
    connection_id: ConnectionIdPath, payload: ConnectionUpdate, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> ConnectionResponse:
    c = await ExtensionService(session, _settings).update(
        connection_id, current_user.id, actions=payload.actions, page_content=payload.page_content,
        domain_rules=payload.domain_rules, request=request,
    )
    view = await _connection_view(session, c)
    await session.commit()
    return view


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_connection(
    connection_id: ConnectionIdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    await ExtensionService(session, _settings).revoke(connection_id, current_user.id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/connections/{connection_id}/activity", response_model=list[ActivityEntry])
async def connection_activity(
    connection_id: ConnectionIdPath, before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[ActivityEntry]:
    rows = await ExtensionService(session, _settings).activity(connection_id, current_user.id, before_id, limit)
    return [ActivityEntry.model_validate(r) for r in rows]


# --- tier 3: the extension's scoped key ------------------------------------
async def extension_context(
    request: Request, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> tuple[User, ExtensionConnection]:
    key = getattr(request.state, "api_key", None)
    connection = await ExtensionService(session, _settings).for_api_key(key.id if key else None)
    if connection is None:
        raise AuthorizationError("This endpoint requires an active browser-extension credential")
    return current_user, connection


@router.get("/status", response_model=ExtensionStatus)
async def extension_status(
    ctx: tuple[User, ExtensionConnection] = Depends(extension_context),
    session: AsyncSession = Depends(get_db_session),
) -> ExtensionStatus:
    user, c = ctx
    key = await session.get(ApiKey, c.api_key_id)
    projects = await ProjectRepository(session).list_page_for_user(user.id, None, 50)
    return ExtensionStatus(
        connected=True, connection_id=c.id, browser=c.browser, permissions=c.permissions or {},
        domain_rules=c.domain_rules or {}, projects=[ProjectRef(id=p.id, name=p.name) for p in projects],
        key_expires_at=key.expires_at if key else None,
    )


@router.delete("/status", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect(
    request: Request, ctx: tuple[User, ExtensionConnection] = Depends(extension_context),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """The extension revokes ITS OWN connection (and key). This can only
    reduce access, so it is safe for the key to be allowed to do it."""
    user, c = ctx
    await ExtensionService(session, _settings).revoke(c.id, user.id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/actions", response_model=ExtensionActionResult, status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limiter("extension_action", 30))],
)
async def run_action(
    payload: ExtensionActionRequest, request: Request,
    ctx: tuple[User, ExtensionConnection] = Depends(extension_context),
    session: AsyncSession = Depends(get_db_session),
) -> ExtensionActionResult:
    user, connection = ctx
    result = await ExtensionActionService(session, _settings).execute(user.id, connection, payload, request)
    response = ExtensionActionResult(**result)
    await session.commit()
    return response


@router.get("/tasks", response_model=TaskFeed)
async def task_feed(
    ctx: tuple[User, ExtensionConnection] = Depends(extension_context),
    session: AsyncSession = Depends(get_db_session),
) -> TaskFeed:
    """Recent research and autonomous-project progress for the side panel.
    Approvals are only COUNTED here: deciding them needs the platform UI."""
    user, _ = ctx
    items: list[TaskItem] = []
    for research, run in await ResearchRepository(session).list_owned(user.id, None, 10):
        items.append(TaskItem(
            kind="research", id=research.id, title=research.title,
            status=run.status if run is not None else "unknown", updated_at=research.updated_at,
        ))
    for project in await AutonomyService(session, _settings).list(user.id, None, 10):
        items.append(TaskItem(
            kind="autonomous_project", id=project.id, title=project.title, status=project.status,
            progress=progress_of(project.milestones), updated_at=project.updated_at,
        ))
    pending = (await session.execute(
        select(func.count()).select_from(ToolApproval).where(
            ToolApproval.user_id == user.id, ToolApproval.status == ApprovalStatus.pending.value
        )
    )).scalar_one()
    items.sort(key=lambda i: i.updated_at, reverse=True)
    return TaskFeed(items=items[:15], pending_approvals=pending)
