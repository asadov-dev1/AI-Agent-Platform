import asyncio
import contextlib

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, UsernameTakenError
from app.database.session import get_session_factory
from app.domain.users.models import User
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio


async def test_create_persists_a_new_user(db_session):
    users = UserRepository(db_session)

    user = await users.create("repo_new_user", "hash")
    await db_session.commit()

    assert user.id is not None
    assert (await users.get_by_username("repo_new_user")).id == user.id


async def test_create_raises_username_taken_for_an_existing_username(db_session):
    users = UserRepository(db_session)
    await users.create("repo_dup", "hash")
    await db_session.commit()

    with pytest.raises(UsernameTakenError) as exc_info:
        await users.create("repo_dup", "other-hash")

    # Must map to the same 409 contract as the service-level pre-check.
    assert isinstance(exc_info.value, ConflictError)
    assert exc_info.value.status_code == 409
    assert exc_info.value.message == "Username is already taken"


async def test_session_stays_usable_and_keeps_earlier_work_after_a_duplicate(db_session):
    """The failed INSERT must roll back only its own SAVEPOINT. Without
    it the whole session is poisoned (PendingRollbackError) and any work
    already pending in the same transaction is lost."""
    users = UserRepository(db_session)
    await users.create("repo_existing", "hash")
    await db_session.commit()

    await users.create("repo_keeper", "hash")  # pending in this transaction
    with pytest.raises(UsernameTakenError):
        await users.create("repo_existing", "hash")

    assert await users.get_by_username("repo_existing") is not None  # session still usable
    await db_session.commit()
    assert await users.get_by_username("repo_keeper") is not None  # earlier work survived


async def test_true_concurrent_insert_loses_cleanly_with_username_taken(db_session):
    """The real race: two independent sessions both pass any pre-check
    and INSERT the same username. The second INSERT blocks on the first
    one's uncommitted unique-index entry, then fails when it commits.
    This also pins the translation to the real constraint name
    (ix_users_username), so a schema rename cannot silently break it."""
    factory = get_session_factory()
    losing_insert: asyncio.Task | None = None
    try:
        async with factory() as winner, factory() as loser:
            await UserRepository(winner).create("repo_race", "hash")  # uncommitted
            losing_insert = asyncio.create_task(
                UserRepository(loser).create("repo_race", "hash")
            )
            await asyncio.sleep(0.2)
            assert not losing_insert.done(), (
                "loser should be blocked on the winner's uncommitted row"
            )

            await winner.commit()

            with pytest.raises(UsernameTakenError):
                await losing_insert
            # The loser's session is still healthy afterwards.
            assert (
                await UserRepository(loser).get_by_username("repo_race")
            ) is not None
    finally:
        # This test deliberately commits through real (non-fixture)
        # sessions to exercise the database's unique index, so its row
        # must be removed explicitly; otherwise a second full-suite run
        # collides on the fixed username.
        if losing_insert is not None and not losing_insert.done():
            losing_insert.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await losing_insert
        async with factory() as cleanup:
            await cleanup.execute(delete(User).where(User.username == "repo_race"))
            await cleanup.commit()


async def test_other_integrity_errors_are_not_reported_as_username_taken(db_session):
    """Only the username unique violation is translated. Any other
    integrity failure is a real bug and must stay loud, not be
    mislabelled as a harmless 'username taken' conflict."""
    users = UserRepository(db_session)

    with pytest.raises(IntegrityError) as exc_info:
        await users.create("repo_null_hash", None)  # NOT NULL violation on password_hash

    assert not isinstance(exc_info.value, UsernameTakenError)
