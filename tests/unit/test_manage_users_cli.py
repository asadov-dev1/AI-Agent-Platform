import pytest
from sqlalchemy import select

from app.domain.audit.models import AuditLog
from app.domain.users.models import User
from app.maintenance import manage_users
from tests.execution_fixtures import create_user


async def test_promote_demote_and_last_admin_guard(independent_session, capsys):
    s = independent_session
    await create_user(s, "cli_one")
    await create_user(s, "cli_two")

    assert await manage_users._run("promote", "cli_one") == 0
    assert await manage_users._run("promote", "cli_one") == 0  # idempotent
    assert await manage_users._run("promote", "nobody") == 1
    # The only admin cannot be demoted...
    assert await manage_users._run("demote", "cli_one") == 1
    # ...but can once another admin exists.
    assert await manage_users._run("promote", "cli_two") == 0
    assert await manage_users._run("demote", "cli_one") == 0
    assert await manage_users._run("list-admins", None) == 0
    out = capsys.readouterr().out
    assert "cli_two" in out and "cli_one\t" not in out.split("list-admins")[-1]

    s.expire_all()
    roles = {u.username: u.role for u in (await s.execute(select(User))).scalars()}
    assert roles == {"cli_one": "user", "cli_two": "admin"}
    actions = [a.action for a in (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars()]
    assert actions == ["cli.user.promote", "cli.user.promote", "cli.user.demote"]


async def test_bootstrap_admin_creates_first_admin_once(independent_session, capsys):
    from app.core.security import verify_password
    from app.domain.audit.models import AuditLog

    s = independent_session
    assert await manage_users._run("bootstrap-admin", "root_admin", "S3cure-Passphrase!") == 0
    s.expire_all()
    user = (await s.execute(select(User).where(User.username == "root_admin"))).scalar_one()
    assert user.role == "admin" and user.is_active
    assert user.password_hash != "S3cure-Passphrase!"
    assert verify_password("S3cure-Passphrase!", user.password_hash)
    audit = (
        await s.execute(select(AuditLog).where(AuditLog.action == "cli.user.bootstrap_admin"))
    ).scalar_one()
    assert audit.actor_user_id is None
    assert "S3cure" not in str(audit.details)

    # Once an admin exists the command refuses, for new and existing names.
    assert await manage_users._run("bootstrap-admin", "second", "S3cure-Passphrase!") == 1
    assert "administrator already exists" in capsys.readouterr().err
    s.expire_all()
    assert (await s.execute(select(User).where(User.username == "second"))).scalar_one_or_none() is None


async def test_bootstrap_admin_never_touches_an_existing_account(independent_session, capsys):
    s = independent_session
    await create_user(s, "existing_user")
    assert await manage_users._run("bootstrap-admin", "existing_user", "S3cure-Passphrase!") == 1
    assert "already exists" in capsys.readouterr().err
    s.expire_all()
    user = (await s.execute(select(User).where(User.username == "existing_user"))).scalar_one()
    assert user.role == "user"


async def test_bootstrap_admin_enforces_registration_rules_without_echoing_password(
    independent_session, capsys
):
    assert await manage_users._run("bootstrap-admin", "root_admin", "short") == 1
    assert await manage_users._run("bootstrap-admin", "ab", "S3cure-Passphrase!") == 1
    err = capsys.readouterr().err
    assert "short" not in err.replace("String should have at least 8 characters", "")
    assert "S3cure" not in err


def test_bootstrap_password_sources(monkeypatch):
    import argparse

    args = argparse.Namespace(password_stdin=False, password_env="BOOTSTRAP_ADMIN_PASSWORD")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "from-env-secret")
    assert manage_users.read_bootstrap_password(args) == "from-env-secret"

    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit):
        manage_users.read_bootstrap_password(args)

    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("piped-secret\n"))
    args.password_stdin = True
    assert manage_users.read_bootstrap_password(args) == "piped-secret"
