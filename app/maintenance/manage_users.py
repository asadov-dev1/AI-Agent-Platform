"""Operator CLI for account roles. Run inside the API container:

    docker compose exec api python -m app.maintenance.manage_users promote <username>
    docker compose exec api python -m app.maintenance.manage_users demote <username>
    docker compose exec api python -m app.maintenance.manage_users list-admins

This is how the FIRST administrator is created (there is deliberately no
HTTP path to self-promotion). Every change is written to the audit log
with no actor (an operator with shell access). Demoting the last active
administrator is refused.
"""
import argparse
import asyncio
import sys

from app.core.logging import configure_logging
from app.database.session import dispose_engine, get_session_factory
from app.repositories.user_repository import UserRepository
from app.services.audit_service import AuditService


async def _run(action: str, username: str | None) -> int:
    factory = get_session_factory()
    async with factory() as session:
        users = UserRepository(session)
        if action == "list-admins":
            from sqlalchemy import select

            from app.domain.users.models import User

            rows = await session.execute(select(User).where(User.role == "admin").order_by(User.id))
            for user in rows.scalars():
                print(f"{user.id}\t{user.username}\t{'active' if user.is_active else 'disabled'}")
            return 0

        user = await users.get_by_username(username or "")
        if user is None:
            print(f"no such user: {username}", file=sys.stderr)
            return 1
        target = "admin" if action == "promote" else "user"
        if user.role == target:
            print(f"{user.username} is already {target}")
            return 0
        if target == "user" and user.is_active and await users.count_active_admins(lock=True) <= 1:
            print("refusing to demote the last active administrator", file=sys.stderr)
            return 1
        previous = user.role
        user.role = target
        await AuditService(session).record(
            f"cli.user.{action}",
            resource_type="user",
            resource_id=user.id,
            details={"from": previous, "to": target},
        )
        await session.commit()
        print(f"{user.username}: {previous} -> {target}")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("action", choices=["promote", "demote", "list-admins"])
    parser.add_argument("username", nargs="?")
    args = parser.parse_args()
    if args.action != "list-admins" and not args.username:
        parser.error("username is required")
    configure_logging()

    async def runner() -> int:
        try:
            return await _run(args.action, args.username)
        finally:
            await dispose_engine()

    return asyncio.run(runner())


if __name__ == "__main__":
    sys.exit(main())
