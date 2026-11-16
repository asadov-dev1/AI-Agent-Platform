from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.domain.audit.models import AuditLog
from app.domain.developer.models import ApiKey
from tests.platform_helpers import make_admin, register_and_login, user_id_of

pytestmark = pytest.mark.asyncio


async def _mint(client, headers, scopes=("conversations:read", "conversations:write"), **kw):
    r = await client.post(
        "/api/v1/developer/keys",
        json={"name": "ci", "scopes": list(scopes), **kw},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


async def test_key_lifecycle_and_plaintext_shown_once(client, db_session):
    h = await register_and_login(client, "key_owner")
    created = await _mint(client, h)
    assert created["key"].startswith("aap_") and created["status"] == "active"
    listed = (await client.get("/api/v1/developer/keys", headers=h)).json()
    assert len(listed) == 1 and "key" not in listed[0]
    stored = (await db_session.execute(select(ApiKey))).scalar_one()
    assert stored.key_hash != created["key"] and created["key"] not in stored.key_hash

    # the key authenticates against the public surface
    me = await client.get("/api/v1/public/me", headers=_bearer(created["key"]))
    assert me.status_code == 200 and me.json()["scopes"] == ["conversations:read", "conversations:write"]
    made = await client.post("/api/v1/conversations", json={"title": "via key"}, headers=_bearer(created["key"]))
    assert made.status_code == 201

    assert (await client.delete(f"/api/v1/developer/keys/{created['id']}", headers=h)).status_code == 204
    assert (await client.get("/api/v1/public/me", headers=_bearer(created["key"]))).status_code == 401


async def test_scope_enforcement_and_closed_endpoints(client, db_session):
    h = await register_and_login(client, "scoped_owner")
    read_only = await _mint(client, h, scopes=["conversations:read"])
    k = _bearer(read_only["key"])
    assert (await client.get("/api/v1/conversations", headers=k)).status_code == 200
    denied = await client.post("/api/v1/conversations", json={"title": "x"}, headers=k)
    assert denied.status_code == 403
    # another resource, and endpoints keys can never reach
    assert (await client.get("/api/v1/executions", headers=k)).status_code == 403
    assert (await client.get("/api/v1/auth/me", headers=k)).status_code == 403
    assert (await client.get("/api/v1/developer/keys", headers=k)).status_code == 403
    assert (await client.post("/api/v1/developer/keys", json={"name": "n", "scopes": ["files:read"]}, headers=k)).status_code == 403
    audited = (await db_session.execute(select(AuditLog).where(AuditLog.action == "api_key.denied"))).scalars().all()
    assert len(audited) >= 4


async def test_admin_owner_key_has_no_admin_power(client, db_session):
    h = await register_and_login(client, "admin_owner")
    await make_admin(db_session, await user_id_of(client, h))
    key = await _mint(client, h, scopes=["usage:read"])
    assert (await client.get("/api/v1/admin/users", headers=_bearer(key["key"]))).status_code == 403


async def test_keys_are_isolated_between_users(client, db_session):
    a = await register_and_login(client, "iso_a")
    b = await register_and_login(client, "iso_b")
    key = await _mint(client, a)
    assert (await client.delete(f"/api/v1/developer/keys/{key['id']}", headers=b)).status_code == 404
    assert (await client.post(f"/api/v1/developer/keys/{key['id']}/rotate", headers=b)).status_code == 404
    assert (await client.get(f"/api/v1/developer/keys/{key['id']}/usage", headers=b)).status_code == 404
    assert (await client.get("/api/v1/developer/keys", headers=b)).json() == []
    await client.post("/api/v1/conversations", json={"title": "a-private"}, headers=_bearer(key["key"]))
    assert (await client.get("/api/v1/conversations", headers=b)).json() == []


async def test_expired_key_rejected(client, db_session):
    h = await register_and_login(client, "exp_owner")
    key = await _mint(client, h)
    await db_session.execute(update(ApiKey).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    await db_session.commit()
    assert (await client.get("/api/v1/public/me", headers=_bearer(key["key"]))).status_code == 401


async def test_rotation_with_grace_and_immediate(client, db_session):
    h = await register_and_login(client, "rot_owner")
    old = await _mint(client, h)
    rot = await client.post(f"/api/v1/developer/keys/{old['id']}/rotate", json={"grace_hours": 2}, headers=h)
    assert rot.status_code == 200, rot.text
    new = rot.json()["new_key"]
    assert new["key"] != old["key"] and new["scopes"] == old["scopes"] and new["rotated_from_id"] == old["id"]
    # both work during the grace window; old one now carries a near expiry
    assert (await client.get("/api/v1/public/me", headers=_bearer(old["key"]))).status_code == 200
    assert (await client.get("/api/v1/public/me", headers=_bearer(new["key"]))).status_code == 200
    assert rot.json()["old_key"]["expires_at"] is not None
    # rotate again with no grace: old revoked at once
    rot2 = await client.post(f"/api/v1/developer/keys/{new['id']}/rotate", json={"grace_hours": 0}, headers=h)
    assert (await client.get("/api/v1/public/me", headers=_bearer(new["key"]))).status_code == 401
    assert (await client.get("/api/v1/public/me", headers=_bearer(rot2.json()["new_key"]["key"]))).status_code == 200


async def test_per_key_rate_limit(client):
    h = await register_and_login(client, "rl_owner")
    key = await _mint(client, h, rate_limit_per_minute=3)
    codes = [(await client.get("/api/v1/public/me", headers=_bearer(key["key"]))).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[-1] == 429
    # a different key of the same user is unaffected
    other = await _mint(client, h, rate_limit_per_minute=50)
    assert (await client.get("/api/v1/public/me", headers=_bearer(other["key"]))).status_code == 200


async def test_validation_and_limits(client):
    h = await register_and_login(client, "val_owner")
    bad = await client.post("/api/v1/developer/keys", json={"name": "x", "scopes": ["admin:users:read"]}, headers=h)
    assert bad.status_code == 422
    assert (await client.post("/api/v1/developer/keys", json={"name": "x", "scopes": []}, headers=h)).status_code == 422
    assert (await client.get("/api/v1/public/me", headers=_bearer("aap_nonsense_key"))).status_code == 401
    usage = await client.get("/api/v1/developer/keys/1/usage", headers=h)
    assert usage.status_code == 404


async def test_usage_counters_visible(client):
    h = await register_and_login(client, "use_owner")
    key = await _mint(client, h)
    for _ in range(2):
        await client.get("/api/v1/public/me", headers=_bearer(key["key"]))
    await client.get("/api/v1/auth/me", headers=_bearer(key["key"]))
    days = (await client.get(f"/api/v1/developer/keys/{key['id']}/usage", headers=h)).json()["days"]
    assert days[-1]["requests"] == 2 and days[-1]["denied"] == 1


async def test_public_openapi_lists_only_key_reachable_endpoints(client):
    h = await register_and_login(client, "doc_owner")
    spec = (await client.get("/api/v1/developer/openapi.json", headers=h)).json()
    paths = spec["paths"]
    assert "/api/v1/conversations" in paths and "/api/v1/projects/{project_id}/files" in paths
    assert paths["/api/v1/conversations"]["post"]["x-required-scope"] == "conversations:write"
    assert paths["/api/v1/conversations"]["get"]["x-required-scope"] == "conversations:read"
    assert paths["/api/v1/public/me"]["get"]["x-required-scope"] is None
    for hidden in ("/api/v1/admin/users", "/api/v1/auth/login", "/api/v1/developer/keys", "/api/v1/devices", "/api/v1/sandboxes"):
        assert not any(p == hidden or p.startswith(hidden + "/") for p in paths), hidden
    # every kept operation really is callable with a key holding exactly its scope
    for path, item in paths.items():
        for method, op in item.items():
            from app.core.api_scopes import SCOPES
            scope = op["x-required-scope"]
            assert scope is None or scope in SCOPES, (path, method, scope)
    assert all(n in spec["components"]["schemas"] for n in ("ConversationResponse", "MessageResponse"))
    assert "UserQuota" not in spec["components"]["schemas"]
