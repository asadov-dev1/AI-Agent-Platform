"""Computer Use & Browser Automation API.

Sessions and actions are owner-scoped (another user's ids answer 404). A
sensitive step needs ``confirmed: true``; agents and workflows go through
the approval gate instead (app/tools/browser_tool.py). Screenshots are
served only to the owner, with ``nosniff`` and no caching.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.browser.models import BrowserAction
from app.domain.users.models import User
from app.schemas.browser import (
    BrowserActionCreate, BrowserActionDetail, BrowserActionResponse, BrowserSessionCreate, BrowserSessionResponse,
    BrowserStatusResponse,
)
from app.services.browser_service import BrowserService

router = APIRouter(prefix="/api/v1/browser", tags=["browser"])
_settings = get_settings()
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)]


def _action(action: BrowserAction, detail: bool = False) -> BrowserActionResponse:
    data = dict(
        id=action.id, session_id=action.session_id, sandbox_id=action.sandbox_id, approval_id=action.approval_id,
        requested_by=action.requested_by, status=action.status, steps=action.steps or [],
        sensitive_category=action.sensitive_category, results=action.results or [], violations=action.violations or [],
        error_code=action.error_code, error=action.error, url=action.url, title=action.title,
        has_screenshot=bool(action.url), created_at=action.created_at,
        completed_at=action.completed_at,
    )
    if detail:
        return BrowserActionDetail(**data, page_text=action.page_text, elements=action.elements or [])
    return BrowserActionResponse(**data)


@router.get("/status", response_model=BrowserStatusResponse)
async def browser_status(current_user: User = Depends(get_current_user)) -> BrowserStatusResponse:
    return BrowserStatusResponse(
        enabled=bool(_settings.browser_enabled and _settings.browser_network),
        allowed_domains=_settings.browser_allowed_domain_list, max_steps=_settings.browser_max_steps,
    )


@router.post("/sessions", response_model=BrowserSessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    payload: BrowserSessionCreate, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("browser_session_create", 10)),
) -> BrowserSessionResponse:
    created = await BrowserService(session).create_session(
        current_user.id, payload.project_id, payload.name, payload.allowed_domains, request=request
    )
    response = BrowserSessionResponse.model_validate(created)
    await session.commit()
    return response


@router.get("/sessions", response_model=list[BrowserSessionResponse])
async def list_sessions(
    limit: Limit = 50, before_id: Before = None,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[BrowserSessionResponse]:
    rows = await BrowserService(session).list_sessions(current_user.id, limit, before_id)
    return [BrowserSessionResponse.model_validate(r) for r in rows]


@router.get("/sessions/{session_id}", response_model=BrowserSessionResponse)
async def get_session(
    session_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> BrowserSessionResponse:
    found = await BrowserService(session).get_session(current_user.id, session_id)
    response = BrowserSessionResponse.model_validate(found)
    await session.commit()  # an expired session is wiped on access
    return response


@router.delete("/sessions/{session_id}", response_model=BrowserSessionResponse)
async def close_session(
    session_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> BrowserSessionResponse:
    closed = await BrowserService(session).close_session(current_user.id, session_id, request)
    response = BrowserSessionResponse.model_validate(closed)
    await session.commit()
    return response


@router.post("/sessions/{session_id}/actions", response_model=BrowserActionResponse, status_code=status.HTTP_202_ACCEPTED)
async def run_actions(
    session_id: IdPath, payload: BrowserActionCreate, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("browser_action", _settings.rate_limit_sandbox_create_per_minute)),
) -> BrowserActionResponse:
    steps = [s.model_dump(exclude_none=True) for s in payload.steps]
    action = await BrowserService(session).submit(
        current_user.id, session_id, steps, "user", confirmed=payload.confirmed, request=request
    )
    response = _action(action)
    await session.commit()
    return response


@router.get("/sessions/{session_id}/actions", response_model=list[BrowserActionResponse])
async def list_actions(
    session_id: IdPath, limit: Limit = 30, before_id: Before = None,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[BrowserActionResponse]:
    rows = await BrowserService(session).list_actions(current_user.id, session_id, limit, before_id)
    return [_action(r) for r in rows]


@router.get("/actions/{action_id}", response_model=BrowserActionDetail)
async def get_action(
    action_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> BrowserActionResponse:
    action = await BrowserService(session).get_action(current_user.id, action_id, detail=True)
    response = _action(action, detail=True)
    await session.commit()
    return response


@router.get("/actions/{action_id}/screenshot")
async def get_screenshot(
    action_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    data = await BrowserService(session).screenshot(current_user.id, action_id)
    return Response(
        content=data, media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/actions/{action_id}/cancel", response_model=BrowserActionResponse)
async def cancel_action(
    action_id: IdPath, current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> BrowserActionResponse:
    action = await BrowserService(session).cancel_action(current_user.id, action_id)
    response = _action(action)
    await session.commit()
    return response
