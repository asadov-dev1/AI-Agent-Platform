"""Super-admin control center: access control, bootstrap, forced password
change, account safeguards, platform settings, public config/contact and
the isolated demo."""
import pytest
from sqlalchemy import select, update

from app.domain.audit.models import AuditLog
from app.domain.platform.models import ContactMessage
from app.domain.users.models import User
from app.maintenance import manage_users
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import PASSWORD, make_admin, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
SA = "/api/v1/super-admin"


async def _make_superadmin(session, user_id: int) -> None:
    await session.execute(update(User).where(User.id == user_id).values(role="superadmin"))
    await session.commit()


async def _superadmin(client, db_session, name="root_sa"):
    headers = await register_and_login(client, name)
    uid = await user_id_of(client, headers)
    await _make_superadmin(db_session, uid)
    return headers, uid


async def test_ordinary_admin_and_user_are_denied(client, db_session):
    user = await register_and_login(client, "plain_user")
    admin = await register_and_login(client, "plain_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    for headers in (user, admin):
        response = await client.get(f"{SA}/dashboard", headers=headers)
        assert response.status_code == 403
    denied = (await db_session.execute(select(AuditLog).where(AuditLog.action == "permission.denied"))).scalars().all()
    assert len(denied) == 2


async def test_superadmin_dashboard_and_user_lifecycle(client, db_session):
    headers, sa_id = await _superadmin(client, db_session)
    target_headers = await register_and_login(client, "target_user")
    target = await user_id_of(client, target_headers)

    dash = await client.get(f"{SA}/dashboard", headers=headers)
    assert dash.status_code == 200, dash.text
    assert dash.json()["users"]["total"] == 2

    assert (await client.post(f"{SA}/users/{sa_id}/suspend", headers=headers, json={})).status_code == 409

    suspended = await client.post(f"{SA}/users/{target}/suspend", headers=headers, json={"reason": "abuse"})
    assert suspended.status_code == 200 and suspended.json()["is_active"] is False
    assert (await client.get("/api/v1/auth/me", headers=target_headers)).status_code == 401
    assert (await client.post(f"{SA}/users/{target}/reactivate", headers=headers, json={})).json()["is_active"]

    wrong = await client.post(f"{SA}/users/{target}/delete", headers=headers, json={"confirm_username": "nope"})
    assert wrong.status_code == 422
    deleted = await client.post(f"{SA}/users/{target}/delete", headers=headers, json={"confirm_username": "target_user"})
    assert deleted.status_code == 200 and deleted.json()["deleted_at"] is not None
    restored = await client.post(f"{SA}/users/{target}/restore", headers=headers)
    assert restored.json()["is_active"] and restored.json()["must_change_password"]

    entry = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "superadmin.user.suspend")
    )).scalar_one()
    assert entry.details["before"] == {"is_active": True}
    assert entry.details["after"] == {"is_active": False}
    assert entry.actor_user_id == sa_id


async def test_forced_reset_blocks_api_until_password_changed(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    await register_and_login(client, "reset_me")
    target = (await db_session.execute(select(User.id).where(User.username == "reset_me"))).scalar_one()

    reset = await client.post(f"{SA}/users/{target}/force-password-reset", headers=headers)
    assert reset.status_code == 200
    temporary = reset.json()["temporary_password"]
    assert temporary not in str((await db_session.execute(select(AuditLog.details))).scalars().all())

    login = await client.post("/api/v1/auth/login", json={"username": "reset_me", "password": temporary})
    assert login.status_code == 200
    h = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await client.get("/api/v1/auth/me", headers=h)
    assert me.json()["must_change_password"] is True
    blocked = await client.get("/api/v1/conversations", headers=h)
    assert blocked.status_code == 403 and blocked.json()["error"] == "password_change_required"

    short = await client.post("/api/v1/auth/password", headers=h, json={"current_password": temporary, "new_password": "short"})
    assert short.status_code == 422
    changed = await client.post(
        "/api/v1/auth/password", headers=h,
        json={"current_password": temporary, "new_password": "a-much-better-passphrase"},
    )
    assert changed.status_code == 204
    assert (await client.get("/api/v1/conversations", headers=h)).status_code == 200


async def test_last_superadmin_cannot_be_demoted_and_admin_cannot_touch_superadmin(client, db_session):
    headers, sa_id = await _superadmin(client, db_session)
    admin = await register_and_login(client, "ordinary_admin")
    admin_id = await user_id_of(client, admin)
    await make_admin(db_session, admin_id)
    response = await client.patch(f"/api/v1/admin/users/{sa_id}", headers=admin, json={"is_active": False})
    assert response.status_code == 403
    # Promote the admin to superadmin, then it may not demote itself, but
    # demoting the original works while one remains.
    assert (await client.put(f"{SA}/users/{admin_id}/role", headers=headers, json={"role": "superadmin"})).status_code == 200
    assert (await client.put(f"{SA}/users/{sa_id}/role", headers=admin, json={"role": "user"})).status_code == 200
    # admin_id is now the only superadmin and cannot demote itself.
    assert (await client.put(f"{SA}/users/{admin_id}/role", headers=admin, json={"role": "user"})).status_code == 409
    # The demoted account has lost access at once (role read per request).
    assert (await client.get(f"{SA}/dashboard", headers=headers)).status_code == 403


async def test_registration_policy_and_setting_validation(client, db_session):
    headers, _ = await _superadmin(client, db_session)

    closed = await client.put(f"{SA}/settings/registration", headers=headers, json={"mode": "closed", "message": "Invite only"})
    assert closed.status_code == 200
    reg = await client.post("/api/v1/auth/register", json={"username": "late_comer", "password": PASSWORD})
    assert reg.status_code == 403 and "Invite only" in reg.text

    bad = await client.put(f"{SA}/settings/maintenance", headers=headers, json={"enabled": "maybe"})
    assert bad.status_code == 422


async def test_maintenance_mode_blocks_api_but_not_operators(independent_session_client):
    """Uses committed rows: the middleware reads settings on its own session."""
    from app.database.session import get_session_factory

    client = independent_session_client
    headers = await register_and_login(client, "maint_sa")
    async with get_session_factory()() as s:
        await _make_superadmin(s, await user_id_of(client, headers))
    assert (await client.put(f"{SA}/settings/registration", headers=headers, json={"mode": "closed"})).status_code == 200
    assert (await client.put(f"{SA}/settings/feature_flags", headers=headers, json={"marketplace": False})).status_code == 200
    flagged = await client.get("/api/v1/marketplace/listings", headers=headers)
    assert flagged.status_code == 403 and flagged.json()["error"] == "feature_disabled"
    assert (await client.put(f"{SA}/settings/maintenance", headers=headers, json={"enabled": True, "message": "Back soon"})).status_code == 200
    blocked = await client.get("/api/v1/conversations", headers=headers)
    assert blocked.status_code == 503 and blocked.json()["error"] == "maintenance_mode"
    assert "Back soon" in blocked.text
    assert (await client.get(f"{SA}/settings", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    public = (await client.get("/api/v1/public/config")).json()
    assert public["maintenance"] is True and public["registration_mode"] == "closed"
    assert public["features"]["marketplace"] is False
    assert (await client.put(f"{SA}/settings/maintenance", headers=headers, json={"enabled": False})).status_code == 200
    assert (await client.get("/api/v1/conversations", headers=headers)).status_code == 200


async def test_public_contact_and_demo(client, db_session):
    ok = await client.post("/api/v1/public/contact", json={
        "kind": "sales", "name": "Ada", "email": "ada@example.com",
        "subject": "Enterprise plan", "message": "We would like a demo for 40 seats.",
    })
    assert ok.status_code == 202
    bot = await client.post("/api/v1/public/contact", json={
        "name": "Bot", "email": "bot@example.com", "subject": "spam", "message": "buy now buy now", "website": "x",
    })
    assert bot.status_code == 202
    rows = (await db_session.execute(select(ContactMessage))).scalars().all()
    assert [r.name for r in rows] == ["Ada"]
    assert (await client.post("/api/v1/public/contact", json={"name": "x", "email": "not-an-email", "subject": "abc", "message": "0123456789"})).status_code == 422

    plans = await client.get("/api/v1/public/plans")
    assert plans.status_code == 200 and isinstance(plans.json(), list)
    assert all("provider_price_ids" not in p for p in plans.json())

    workspace = await client.get("/api/v1/demo/workspace")
    assert workspace.status_code == 200 and workspace.json()["simulated"] is True
    reply = await client.post("/api/v1/demo/chat", json={"agent": "coder", "message": "fix my bug"})
    assert reply.status_code == 200 and reply.json()["simulated"] is True
    assert (await client.post("/api/v1/demo/chat", json={"agent": "root", "message": "x"})).status_code == 422


async def test_bootstrap_superadmin_runs_once(independent_session_client, capsys):
    """Commits on its own sessions; the fixture truncates afterwards."""
    from app.database.session import get_session_factory

    async with get_session_factory()() as s:
        assert await manage_users._bootstrap_superadmin(s, "Owner@Example.com", "short") == 1
    async with get_session_factory()() as s:
        assert await manage_users._bootstrap_superadmin(s, "Owner@Example.com", "a-strong-initial-pass") == 0
    async with get_session_factory()() as s:
        assert await manage_users._bootstrap_superadmin(s, "other@example.com", "a-strong-initial-pass") == 1
    async with get_session_factory()() as s:
        user = (await s.execute(select(User).where(User.username == "owner@example.com"))).scalar_one()
    assert user.role == "superadmin" and user.must_change_password
    assert user.password_hash.startswith("$argon2id$")
    assert "a-strong-initial-pass" not in capsys.readouterr().out
