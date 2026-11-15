import pytest

from app.core.config import get_settings
from app.core.exceptions import ConflictError, UsernameTakenError
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.services.authentication_service import AuthenticationService

pytestmark = pytest.mark.asyncio


def _service(session) -> AuthenticationService:
    return AuthenticationService(
        UserRepository(session), RefreshTokenRepository(session), get_settings()
    )


async def test_precheck_rejects_an_existing_username(db_session):
    service = _service(db_session)
    await service.register("svc_taken", "hunter22222")
    await db_session.commit()

    with pytest.raises(ConflictError, match="Username is already taken"):
        await service.register("svc_taken", "hunter22222")


async def test_register_reports_a_conflict_when_the_precheck_was_stale(db_session, monkeypatch):
    """Simulates losing the race: get_by_username() says 'free' (the
    other request hasn't committed yet) but the INSERT hits the unique
    index. That must surface as the same controlled conflict -- not a
    raw IntegrityError / HTTP 500."""
    service = _service(db_session)
    await service.register("svc_stale", "hunter22222")
    await db_session.commit()

    async def _stale_precheck(self, username):
        return None

    monkeypatch.setattr(UserRepository, "get_by_username", _stale_precheck)

    with pytest.raises(UsernameTakenError, match="Username is already taken"):
        await service.register("svc_stale", "hunter22222")
