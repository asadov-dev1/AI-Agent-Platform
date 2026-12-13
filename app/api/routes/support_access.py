"""The account owner's side of support access (``/api/v1/account/support-access``).

Only an interactive session of the account owner can approve, deny or
revoke: an API key can never consent on the user's behalf. Grants of
other users are reported as not found.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.exceptions import AuthorizationError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.services.support_access_service import SupportAccessService

router = APIRouter(
    prefix="/api/v1/account/support-access",
    tags=["support-access"],
    dependencies=[Depends(rate_limiter("support_access", 60))],
)


def _interactive(request: Request, user: User = Depends(get_current_user)) -> User:
    if getattr(request.state, "api_key", None) is not None:
        raise AuthorizationError("Support access decisions require a signed-in session")
    return user


Owner = Annotated[User, Depends(_interactive)]
Session = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("")
async def my_grants(user: Owner, session: Session) -> list[dict]:
    return await SupportAccessService(session).list_for_user(user.id)


@router.post("/{grant_id}/{decision}")
async def decide(
    grant_id: Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)],
    decision: Literal["approve", "deny", "revoke"],
    request: Request, user: Owner, session: Session,
) -> dict:
    grant = await SupportAccessService(session).decide(user, grant_id, decision, request)
    await session.commit()
    return grant
