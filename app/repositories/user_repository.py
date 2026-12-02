from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UsernameTakenError
from app.domain.users.models import User

_UNIQUE_VIOLATION_SQLSTATE = "23505"
# Name of the unique index on users.username (see the initial migration).
# test_user_repository pins this against the real database.
_USERNAME_UNIQUE_INDEX = "ix_users_username"


def _is_username_conflict(exc: IntegrityError) -> bool:
    """True only for a unique violation of the username index -- not for
    any other integrity failure, which must not be mislabelled."""
    driver_error = exc.orig
    constraint = getattr(getattr(driver_error, "__cause__", None), "constraint_name", None)
    return (
        getattr(driver_error, "sqlstate", None) == _UNIQUE_VIOLATION_SQLSTATE
        and constraint == _USERNAME_UNIQUE_INDEX
    )


class UserRepository:
    """Sole owner of persistence concerns for the User aggregate."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_by_id(self, user_id: int) -> User | None:
        return await self._session.get(User, user_id)

    async def get_by_username(self, username: str) -> User | None:
        result = await self._session.execute(
            select(User).where(User.username == username)
        )
        return result.scalar_one_or_none()

    async def create(self, username: str, password_hash: str) -> User:
        """Inserts a user; raises UsernameTakenError if the username exists.

        The unique index is the authoritative duplicate check: a
        pre-check SELECT alone cannot stop two concurrent registrations
        that both see the name as free. The INSERT runs in a SAVEPOINT so
        that losing the race rolls back only this statement -- the
        caller's session and any earlier work in its transaction stay
        usable (a failed flush otherwise poisons the whole session).
        """
        user = User(username=username, password_hash=password_hash)
        try:
            async with self._session.begin_nested():
                self._session.add(user)
                await self._session.flush()
        except IntegrityError as exc:
            if _is_username_conflict(exc):
                raise UsernameTakenError() from exc
            raise
        return user

    async def list_page(
        self, *, before_id: int | None = None, limit: int = 50, search: str | None = None
    ) -> list[User]:
        statement = select(User)
        if before_id is not None:
            statement = statement.where(User.id < before_id)
        if search:
            # Prefix match on the indexed column; "%" and "_" are literals.
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(User.username.like(f"{escaped}%", escape="\\"))
        result = await self._session.execute(statement.order_by(User.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def count_active_admins(self, *, lock: bool = False) -> int:
        """Number of active administrators (super administrators included). With ``lock`` the admin rows
        are locked first, so two concurrent "remove the last admin"
        requests cannot both pass the check."""
        from sqlalchemy import func

        if lock:
            await self._session.execute(
                select(User.id)
                .where(User.role.in_(("admin", "superadmin")), User.is_active.is_(True))
                .with_for_update()
            )
        result = await self._session.execute(
            select(func.count(User.id)).where(User.role.in_(("admin", "superadmin")), User.is_active.is_(True))
        )
        return int(result.scalar_one())
