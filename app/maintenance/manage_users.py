"""Operator CLI for account roles. Run inside the API container:

    docker compose exec api python -m app.maintenance.manage_users promote <username>
    docker compose exec api python -m app.maintenance.manage_users demote <username>
    docker compose exec api python -m app.maintenance.manage_users list-admins
    docker compose exec -it api python -m app.maintenance.manage_users bootstrap-admin <username>

``bootstrap-admin`` creates the FIRST administrator on a fresh install
(there is deliberately no HTTP path to self-promotion and no default
account). The password is never a command-line argument and never
stored in the repository: it is taken from an interactive hidden prompt
(asked twice), from ``--password-stdin``, or from the environment
variable named by ``--password-env`` (default BOOTSTRAP_ADMIN_PASSWORD,
for non-interactive provisioning -- unset it afterwards). It refuses to
run once any administrator exists, and never touches an existing
account. Every change is written to the audit log with no actor (an
operator with shell access). Demoting the last active administrator is
refused.
"""
import argparse
import asyncio
import getpass
import os
import sys

from pydantic import ValidationError

from app.core.security import hash_password_async
from app.schemas.auth import RegisterRequest

from app.core.logging import configure_logging
from app.database.session import dispose_engine, get_session_factory
from app.repositories.user_repository import UserRepository
from app.services.audit_service import AuditService


async def _bootstrap_admin(session, username: str, password: str) -> int:
    try:
        # Same username/password rules as public registration.
        RegisterRequest(username=username, password=password)
    except ValidationError as exc:
        # Messages only; pydantic's input echo would print the password.
        for error in exc.errors():
            print(f"invalid {error['loc'][0]}: {error['msg']}", file=sys.stderr)
        return 1
    users = UserRepository(session)
    # Serialise concurrent bootstraps: the advisory lock is held until commit.
    from sqlalchemy import text

    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('bootstrap-admin'))"))
    from sqlalchemy import func, select

    from app.domain.users.models import User

    existing = (
        await session.execute(select(func.count(User.id)).where(User.role == "admin"))
    ).scalar_one()
    if existing:
        print(
            "refusing to bootstrap: an administrator already exists "
            "(use 'promote' for further admins)",
            file=sys.stderr,
        )
        return 1
    if await users.get_by_username(username) is not None:
        print(
            f"refusing to bootstrap: '{username}' already exists "
            "(use 'promote' to make an existing account an administrator)",
            file=sys.stderr,
        )
        return 1
    user = await users.create(username, await hash_password_async(password))
    user.role = "admin"
    await AuditService(session).record(
        "cli.user.bootstrap_admin",
        resource_type="user",
        resource_id=user.id,
        details={"username": username},
    )
    await session.commit()
    print(f"created administrator '{username}' (id {user.id})")
    return 0


async def _run(action: str, username: str | None, password: str | None = None) -> int:
    factory = get_session_factory()
    async with factory() as session:
        users = UserRepository(session)
        if action == "bootstrap-admin":
            return await _bootstrap_admin(session, username or "", password or "")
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


def read_bootstrap_password(args: argparse.Namespace) -> str:
    """Password from stdin, the named environment variable, or a hidden
    prompt -- never from argv (visible in the process list)."""
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    from_env = os.environ.get(args.password_env)
    if from_env:
        return from_env
    if not sys.stdin.isatty():
        raise SystemExit(
            f"no password: set {args.password_env}, use --password-stdin, or run with a TTY (-it)"
        )
    first = getpass.getpass("Administrator password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("passwords do not match")
    return first


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("action", choices=["promote", "demote", "list-admins", "bootstrap-admin"])
    parser.add_argument("username", nargs="?")
    parser.add_argument("--password-stdin", action="store_true", help="bootstrap-admin: read the password from stdin")
    parser.add_argument(
        "--password-env",
        default="BOOTSTRAP_ADMIN_PASSWORD",
        help="bootstrap-admin: environment variable holding the password",
    )
    args = parser.parse_args()
    if args.action != "list-admins" and not args.username:
        parser.error("username is required")
    password = read_bootstrap_password(args) if args.action == "bootstrap-admin" else None
    configure_logging()

    async def runner() -> int:
        try:
            return await _run(args.action, args.username, password)
        finally:
            await dispose_engine()

    return asyncio.run(runner())


if __name__ == "__main__":
    sys.exit(main())
