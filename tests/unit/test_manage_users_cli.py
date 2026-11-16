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
