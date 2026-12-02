"""Platform RBAC, the admin API and the audit trail."""
from sqlalchemy import select

from app.core.permissions import Permission, permissions_for_role, role_has_permission
from app.domain.audit.models import AuditLog
from app.domain.users.refresh_token_model import RefreshToken
from tests.platform_helpers import PASSWORD, make_admin, register_and_login, user_id_of


def test_unknown_role_has_no_permissions():
    assert permissions_for_role("nobody") == frozenset()
    assert not role_has_permission("user", Permission.admin_users_read)
    # Administrators hold every platform permission except the super-admin
    # control center; only the superadmin role holds that one.
    assert all(role_has_permission("admin", p) for p in Permission if p is not Permission.superadmin_access)
    assert not role_has_permission("admin", Permission.superadmin_access)
    assert all(role_has_permission("superadmin", p) for p in Permission)


async def test_me_reports_role_and_permissions(client, db_session):
    headers = await register_and_login(client, "rbac_me")
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["role"] == "user" and me["permissions"] == []

    await make_admin(db_session, me["id"])
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    # The role is read from the database per request: the SAME token now
    # carries admin permissions, with no re-login.
    assert me["role"] == "admin"
    assert "admin:users:write" in me["permissions"]


async def test_admin_endpoints_reject_regular_users_and_audit_the_denial(client, db_session):
    headers = await register_and_login(client, "rbac_plain")
    uid = await user_id_of(client, headers)
    for method, path in [
        ("get", "/api/v1/admin/users"),
        ("get", "/api/v1/admin/overview"),
        ("get", "/api/v1/admin/audit-logs"),
        ("get", "/api/v1/admin/metrics/summary"),
        ("get", "/api/v1/agents/moderation/pending"),
    ]:
        response = await getattr(client, method)(path, headers=headers)
        assert response.status_code == 403, path
        assert response.json()["error"] == "authorization_error"

    response = await client.patch(
        f"/api/v1/admin/users/{uid}", json={"role": "admin"}, headers=headers
    )
    assert response.status_code == 403  # no self-promotion

    denied = (
        await db_session.execute(
            select(AuditLog).where(
                AuditLog.action == "permission.denied", AuditLog.actor_user_id == uid
            )
        )
    ).scalars().all()
    assert len(denied) == 6
    assert {d.outcome for d in denied} == {"denied"}
    assert denied[0].details["permission"].startswith("admin:")


async def test_admin_endpoints_require_authentication(client):
    assert (await client.get("/api/v1/admin/users")).status_code in (401, 403)


async def test_admin_can_list_and_update_users_with_audit(client, db_session):
    admin_headers = await register_and_login(client, "rbac_admin")
    admin_id = await user_id_of(client, admin_headers)
    await make_admin(db_session, admin_id)
    target_headers = await register_and_login(client, "rbac_target")
    target_id = await user_id_of(client, target_headers)

    listed = await client.get("/api/v1/admin/users?search=rbac_t", headers=admin_headers)
    assert listed.status_code == 200
    assert [u["username"] for u in listed.json()] == ["rbac_target"]
    assert "password_hash" not in listed.json()[0]

    # "%" in a search is a literal, not a wildcard.
    wildcard = await client.get("/api/v1/admin/users?search=%25", headers=admin_headers)
    assert wildcard.json() == []

    promoted = await client.patch(
        f"/api/v1/admin/users/{target_id}", json={"role": "admin"}, headers=admin_headers
    )
    assert promoted.status_code == 200 and promoted.json()["role"] == "admin"
    assert (await client.get("/api/v1/admin/users", headers=target_headers)).status_code == 200

    logs = await client.get(
        "/api/v1/admin/audit-logs?action=admin.user.update", headers=admin_headers
    )
    assert logs.status_code == 200
    entry = logs.json()[0]
    assert entry["actor_user_id"] == admin_id
    assert entry["resource_id"] == str(target_id)
    assert entry["details"]["changes"]["role"] == {"from": "user", "to": "admin"}

    assert (
        await client.patch(
            "/api/v1/admin/users/999999", json={"role": "admin"}, headers=admin_headers
        )
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/v1/admin/users/{target_id}", json={"role": "root"}, headers=admin_headers
        )
    ).status_code == 422


async def test_last_active_admin_cannot_be_removed(client, db_session):
    headers = await register_and_login(client, "rbac_only_admin")
    admin_id = await user_id_of(client, headers)
    await make_admin(db_session, admin_id)

    for change in ({"role": "user"}, {"is_active": False}):
        response = await client.patch(
            f"/api/v1/admin/users/{admin_id}", json=change, headers=headers
        )
        assert response.status_code == 409, change
    # Still an admin.
    assert (await client.get("/api/v1/admin/users", headers=headers)).status_code == 200


async def test_deactivating_a_user_cuts_off_access_and_refresh_tokens(client, db_session):
    admin_headers = await register_and_login(client, "rbac_admin2")
    await make_admin(db_session, await user_id_of(client, admin_headers))
    victim_headers = await register_and_login(client, "rbac_victim")
    victim_id = await user_id_of(client, victim_headers)

    response = await client.patch(
        f"/api/v1/admin/users/{victim_id}", json={"is_active": False}, headers=admin_headers
    )
    assert response.status_code == 200 and response.json()["is_active"] is False

    # The already-issued access token stops working immediately...
    assert (await client.get("/api/v1/auth/me", headers=victim_headers)).status_code == 401
    # ...every refresh token is revoked...
    tokens = (
        await db_session.execute(select(RefreshToken).where(RefreshToken.user_id == victim_id))
    ).scalars().all()
    assert tokens and all(t.revoked_at is not None for t in tokens)
    # ...and the account cannot log in again.
    login = await client.post(
        "/api/v1/auth/login", json={"username": "rbac_victim", "password": PASSWORD}
    )
    assert login.status_code == 401


async def test_auth_events_are_audited_without_storing_failed_usernames(client, db_session):
    headers = await register_and_login(client, "rbac_audited")
    uid = await user_id_of(client, headers)
    failed = await client.post(
        "/api/v1/auth/login", json={"username": "my-secret-typo", "password": "wrong-password"}
    )
    assert failed.status_code == 401
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204

    rows = (await db_session.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()
    by_action = [(r.action, r.outcome, r.actor_user_id) for r in rows]
    assert ("auth.register", "success", uid) in by_action
    assert ("auth.login", "success", uid) in by_action
    assert ("auth.login", "failure", None) in by_action
    assert ("auth.logout", "success", uid) in by_action
    # A failed login's username is untrusted input (often a mistyped
    # password); it must not be persisted anywhere in the audit row.
    failure = next(r for r in rows if r.outcome == "failure")
    assert "my-secret-typo" not in str(failure.details)


async def test_audit_details_are_sanitized(db_session):
    from app.services.audit_service import AuditService

    entry = await AuditService(db_session).record(
        "test.action", details={"password": "hunter2", "note": "ok"}
    )
    assert entry.details["note"] == "ok"
    assert "hunter2" not in str(entry.details)


async def test_metrics_summary_is_scoped_to_the_caller(client, db_session):
    from app.repositories.conversation_repository import ConversationRepository
    from app.repositories.execution_metrics_repository import ExecutionMetricsRepository
    from app.repositories.execution_repository import ExecutionRepository
    from app.repositories.message_repository import MessageRepository

    owner_headers = await register_and_login(client, "metrics_owner")
    owner_id = await user_id_of(client, owner_headers)
    other_headers = await register_and_login(client, "metrics_other")
    admin_headers = await register_and_login(client, "metrics_admin")
    await make_admin(db_session, await user_id_of(client, admin_headers))

    conversation = await ConversationRepository(db_session).create(owner_id)
    message = await MessageRepository(db_session).add(
        conversation.id, "assistant", "done", "completed"
    )
    await ExecutionRepository(db_session).create(
        execution_id=message.id,
        conversation_id=conversation.id,
        user_id=owner_id,
        status="completed",
        selected_agent_id="general_agent",
        selected_model="m",
    )
    await ExecutionMetricsRepository(db_session).record(
        message_id=message.id, status="completed", latency_ms=120, retry_count=0,
        model="m", agent_id="general_agent",
    )
    await db_session.commit()

    mine = (await client.get("/api/v1/metrics/summary", headers=owner_headers)).json()
    assert mine["scope"] == "user" and mine["total_count"] == 1

    theirs = (await client.get("/api/v1/metrics/summary", headers=other_headers)).json()
    assert theirs["total_count"] == 0 and theirs["by_model"] == {}

    platform = await client.get("/api/v1/admin/metrics/summary", headers=admin_headers)
    assert platform.status_code == 200
    assert platform.json()["scope"] == "platform" and platform.json()["total_count"] == 1
    assert (
        await client.get("/api/v1/admin/metrics/summary", headers=owner_headers)
    ).status_code == 403


async def test_admin_overview_reports_real_counts(client, db_session):
    headers = await register_and_login(client, "overview_admin")
    await make_admin(db_session, await user_id_of(client, headers))
    overview = (await client.get("/api/v1/admin/overview", headers=headers)).json()
    assert overview["users"]["total"] == 1
    assert overview["users"]["admins"] == 1
    assert overview["outbox"]["oldest_pending_age_seconds"] is None
    assert overview["usage_last_24h"] == {"total_tokens": 0, "total_cost_usd": "0.000000"}
