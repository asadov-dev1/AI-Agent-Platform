"""Proactive AI: monitors, recurring goals, priorities, notification preferences."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.core.exceptions import ValidationAppError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.proactive_repository import ProactiveRepository
from app.schemas.proactive import (
    EmailAddressRequest,
    EmailVerifyRequest,
    GoalCreate,
    GoalEventResponse,
    GoalResponse,
    GoalUpdate,
    MonitorCheckResponse,
    MonitorCreate,
    MonitorResponse,
    MonitorUpdate,
    PreferencesPayload,
    PreferencesResponse,
    PriorityItem,
)
from app.services import email_service
from app.services.proactive_service import ProactiveService

router = APIRouter(prefix="/api/v1/proactive", tags=["proactive"])
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


# ---- monitors
@router.post("/monitors", response_model=MonitorResponse, status_code=status.HTTP_201_CREATED)
async def create_monitor(payload: MonitorCreate, user: User = Depends(get_current_user),
                         session: AsyncSession = Depends(get_db_session)):
    monitor = await ProactiveService(session).create_monitor(user.id, payload)
    response = MonitorResponse.model_validate(monitor)
    await session.commit()
    return response


@router.get("/monitors", response_model=list[MonitorResponse])
async def list_monitors(before_id: BeforeIdQuery = None, limit: int = Query(default=50, ge=1, le=100),
                        user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return [MonitorResponse.model_validate(m) for m in await ProactiveRepository(session).monitors(user.id, before_id, limit)]


@router.get("/monitors/{monitor_id}", response_model=MonitorResponse)
async def get_monitor(monitor_id: IdPath, user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)):
    return MonitorResponse.model_validate(await ProactiveService(session).get_monitor(monitor_id, user.id))


@router.patch("/monitors/{monitor_id}", response_model=MonitorResponse)
async def update_monitor(monitor_id: IdPath, payload: MonitorUpdate, user: User = Depends(get_current_user),
                         session: AsyncSession = Depends(get_db_session)):
    m = await ProactiveService(session).update_monitor(monitor_id, user.id, payload)
    response = MonitorResponse.model_validate(m)
    await session.commit()
    return response


@router.post("/monitors/{monitor_id}/{action}", response_model=MonitorResponse)
async def monitor_action(monitor_id: IdPath, action: Annotated[str, Path(pattern="^(pause|resume|cancel|check)$")],
                         user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    service = ProactiveService(session)
    m = await (service.check_now(monitor_id, user.id) if action == "check"
               else service.set_monitor_status(monitor_id, user.id, action))
    response = MonitorResponse.model_validate(m)
    await session.commit()
    return response


@router.get("/monitors/{monitor_id}/checks", response_model=list[MonitorCheckResponse])
async def monitor_history(monitor_id: IdPath, before_id: BeforeIdQuery = None,
                          limit: int = Query(default=50, ge=1, le=100),
                          user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    await ProactiveService(session).get_monitor(monitor_id, user.id)
    rows = await ProactiveRepository(session).checks(monitor_id, user.id, before_id, limit)
    return [MonitorCheckResponse.model_validate(r) for r in rows]


# ---- goals
@router.post("/goals", response_model=GoalResponse, status_code=status.HTTP_201_CREATED)
async def create_goal(payload: GoalCreate, user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)):
    goal = await ProactiveService(session).create_goal(user.id, payload)
    response = GoalResponse.model_validate(goal)
    await session.commit()
    return response


@router.get("/goals", response_model=list[GoalResponse])
async def list_goals(before_id: BeforeIdQuery = None, limit: int = Query(default=50, ge=1, le=100),
                     user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    rows = await ProactiveRepository(session).goals(user.id, only_open=False, before_id=before_id, limit=limit)
    return [GoalResponse.model_validate(g) for g in rows]


@router.get("/priorities", response_model=list[PriorityItem])
async def priorities(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return [PriorityItem(goal=GoalResponse.model_validate(i["goal"]), score=i["score"], reasons=i["reasons"])
            for i in await ProactiveService(session).priorities(user.id)]


@router.get("/goals/{goal_id}", response_model=GoalResponse)
async def get_goal(goal_id: IdPath, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(get_db_session)):
    return GoalResponse.model_validate(await ProactiveService(session).get_goal(goal_id, user.id))


@router.patch("/goals/{goal_id}", response_model=GoalResponse)
async def update_goal(goal_id: IdPath, payload: GoalUpdate, user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)):
    g = await ProactiveService(session).update_goal(goal_id, user.id, payload)
    response = GoalResponse.model_validate(g)
    await session.commit()
    return response


@router.post("/goals/{goal_id}/{action}", response_model=GoalResponse)
async def goal_action(goal_id: IdPath, action: Annotated[str, Path(pattern="^(pause|resume|cancel)$")],
                      user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    g = await ProactiveService(session).set_goal_status(goal_id, user.id, action)
    response = GoalResponse.model_validate(g)
    await session.commit()
    return response


@router.get("/goals/{goal_id}/events", response_model=list[GoalEventResponse])
async def goal_history(goal_id: IdPath, before_id: BeforeIdQuery = None,
                       limit: int = Query(default=50, ge=1, le=100),
                       user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    await ProactiveService(session).get_goal(goal_id, user.id)
    rows = await ProactiveRepository(session).goal_events(goal_id, user.id, before_id, limit)
    return [GoalEventResponse.model_validate(r) for r in rows]


# ---- notification preferences
def _prefs_out(row) -> PreferencesResponse:
    out = PreferencesResponse.model_validate(row, from_attributes=True)
    out.email_available = email_service.email_enabled()
    return out


@router.get("/notification-preferences", response_model=PreferencesResponse)
async def get_preferences(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return _prefs_out(await ProactiveService(session).get_prefs(user.id))


@router.put("/notification-preferences", response_model=PreferencesResponse)
async def put_preferences(payload: PreferencesPayload, user: User = Depends(get_current_user),
                          session: AsyncSession = Depends(get_db_session)):
    row = await ProactiveService(session).put_prefs(user.id, payload)
    response = _prefs_out(row)
    await session.commit()
    return response


@router.post("/notification-preferences/email", response_model=PreferencesResponse)
async def start_email_verification(payload: EmailAddressRequest, user: User = Depends(get_current_user),
                                   session: AsyncSession = Depends(get_db_session)):
    """Sets the notification address and mails a verification code."""
    row = await ProactiveService(session).start_email_verification(user.id, payload.address)
    response = _prefs_out(row)
    await session.commit()
    return response


@router.post("/notification-preferences/email/verify", response_model=PreferencesResponse)
async def verify_email(payload: EmailVerifyRequest, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    try:
        row = await ProactiveService(session).verify_email(user.id, payload.code)
    except ValidationAppError:
        await session.commit()  # persist the attempt count / expiry so the cap holds
        raise
    response = _prefs_out(row)
    await session.commit()
    return response


@router.delete("/notification-preferences/email", response_model=PreferencesResponse)
async def remove_email(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    row = await ProactiveService(session).remove_email(user.id)
    response = _prefs_out(row)
    await session.commit()
    return response
