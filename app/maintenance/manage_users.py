"""Operator CLI for account roles. Run inside the API container:

    docker compose exec api python -m app.maintenance.manage_users promote <username>
    docker compose exec api python -m app.maintenance.manage_users demote <username>
    docker compose exec api python -m app.maintenance.manage_users list-admins
    docker compose exec -it api python -m app.maintenance.manage_users bootstrap-admin <username>
    docker compose exec api python -m app.maintenance.manage_users bootstrap-superadmin
    docker compose exec -it api python -m app.maintenance.manage_users reset-password <username>

``bootstrap-superadmin`` creates the single initial SUPER administrator
from SUPERADMIN_BOOTSTRAP_EMAIL (the sign-in name) and
SUPERADMIN_BOOTSTRAP_PASSWORD (both server-side environment only; never
committed). The password is hashed with Argon2id, the account must
replace it at first sign-in (``must_change_password``), and the command
refuses to run once any super administrator exists or if the sign-in
name is already taken -- so it works exactly once. Unset
SUPERADMIN_BOOTSTRAP_PASSWORD afterwards.

``reset-password`` is the operator recovery path (e.g. a locked-out super
administrator): it sets a new password (prompt / --password-stdin /
--password-env) and requires a change at next sign-in; all sessions end.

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


SUPERADMIN_MIN_PASSWORD = 12


async def _bootstrap_superadmin(session, email: str, password: str) -> int:
    from sqlalchemy import func, select, text

    from app.domain.users.models import User

    email = email.strip().lower()
    if "@" not in email or not 3 <= len(email) <= 64:
        print("invalid SUPERADMIN_BOOTSTRAP_EMAIL", file=sys.stderr)
        return 1
    if len(password) < SUPERADMIN_MIN_PASSWORD or len(password) > 128:
        print(f"SUPERADMIN_BOOTSTRAP_PASSWORD must be {SUPERADMIN_MIN_PASSWORD}-128 characters", file=sys.stderr)
        return 1
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('bootstrap-superadmin'))"))
    if (await session.execute(select(func.count(User.id)).where(User.role == "superadmin"))).scalar_one():
        print("refusing to bootstrap: a super administrator already exists", file=sys.stderr)
        return 1
    users = UserRepository(session)
    if await users.get_by_username(email) is not None:
        # Never adopt an existing account: someone may have registered the
        # name to be promoted. Resolve manually.
        print(f"refusing to bootstrap: an account named '{email}' already exists", file=sys.stderr)
        return 1
    user = await users.create(email, await hash_password_async(password))
    user.role = "superadmin"
    user.must_change_password = True
    await AuditService(session).record(
        "cli.user.bootstrap_superadmin", resource_type="user", resource_id=user.id,
        details={"username": email},
    )
    await session.commit()
    print(f"created super administrator '{email}' (id {user.id}); password change required at first sign-in")
    return 0


async def _reset_password(session, username: str, password: str) -> int:
    if not 8 <= len(password) <= 128:
        print("password must be 8-128 characters", file=sys.stderr)
        return 1
    from app.repositories.refresh_token_repository import RefreshTokenRepository

    user = await UserRepository(session).get_by_username(username)
    if user is None:
        print(f"no such user: {username}", file=sys.stderr)
        return 1
    user.password_hash = await hash_password_async(password)
    user.must_change_password = True
    await RefreshTokenRepository(session).revoke_all_for_user(user.id)
    await AuditService(session).record(
        "cli.user.reset_password", resource_type="user", resource_id=user.id,
        details={"must_change_password": True},
    )
    await session.commit()
    print(f"password reset for '{username}'; change required at next sign-in")
    return 0


async def _run(action: str, username: str | None, password: str | None = None) -> int:
    factory = get_session_factory()
    async with factory() as session:
        users = UserRepository(session)
        if action == "bootstrap-admin":
            return await _bootstrap_admin(session, username or "", password or "")
        if action == "bootstrap-superadmin":
            return await _bootstrap_superadmin(session, username or "", password or "")
        if action == "reset-password":
            return await _reset_password(session, username or "", password or "")
        if action == "list-admins":
            from sqlalchemy import select

            from app.domain.users.models import User

            rows = await session.execute(select(User).where(User.role.in_(("admin", "superadmin"))).order_by(User.id))
            for user in rows.scalars():
                print(f"{user.id}\t{user.username}\t{user.role}\t{'active' if user.is_active else 'disabled'}")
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
    parser.add_argument(
        "action",
        choices=["promote", "demote", "list-admins", "bootstrap-admin", "bootstrap-superadmin", "reset-password"],
    )
    parser.add_argument("username", nargs="?")
    parser.add_argument("--password-stdin", action="store_true", help="bootstrap-admin: read the password from stdin")
    parser.add_argument(
        "--password-env",
        default="BOOTSTRAP_ADMIN_PASSWORD",
        help="bootstrap-admin: environment variable holding the password",
    )
    args = parser.parse_args()
    if args.action == "bootstrap-superadmin":
        args.username = os.environ.get("SUPERADMIN_BOOTSTRAP_EMAIL", "")
        args.password_env = "SUPERADMIN_BOOTSTRAP_PASSWORD"
        if not args.username:
            parser.error("SUPERADMIN_BOOTSTRAP_EMAIL is not set")
    if args.action != "list-admins" and not args.username:
        parser.error("username is required")
    password = (
        read_bootstrap_password(args)
        if args.action in ("bootstrap-admin", "bootstrap-superadmin", "reset-password")
        else None
    )
    configure_logging()

    async def runner() -> int:
        try:
            return await _run(args.action, args.username, password)
        finally:
            await dispose_engine()

    return asyncio.run(runner())


if __name__ == "__main__":
    sys.exit(main())
