"""Phase 12: publishing lifecycle, installs, permissions, discovery,
moderation, integrations and analytics."""
import pytest
from sqlalchemy import text

from app.marketplace import safe_http
from tests.platform_helpers import make_admin, register_and_login, user_id_of

AGENT_CONTENT = {
    "system_prompt": "You are a careful calculation helper agent.",
    "allowed_tool_ids": ["calculator"],
}
AGENT_CAPS = ["tool:calculator"]
INTEGRATION_CONTENT = {
    "base_url": "https://api.example-service.com/v1",
    "auth": {"type": "api_key", "header": "X-Api-Key", "prefix": ""},
    "health_check": {"path": "/ping", "expected_status": [200]},
}
INTEGRATION_CAPS = ["network:api.example-service.com", "secret:credentials"]
OAUTH_CONTENT = {
    "base_url": "https://api.oauth-service.com",
    "auth": {"type": "oauth2", "oauth": {
        "authorize_url": "https://auth.oauth-service.com/authorize",
        "token_url": "https://auth.oauth-service.com/token", "scopes": ["read"]}},
    "health_check": {"path": "/me"},
}
OAUTH_CAPS = ["network:api.oauth-service.com", "network:auth.oauth-service.com",
              "network:auth.oauth-service.com", "secret:credentials", "oauth:read"]


async def _people(client, db_session):
    pub = await register_and_login(client, "mp_pub")
    other = await register_and_login(client, "mp_other")
    buyer = await register_and_login(client, "mp_buyer")
    admin = await register_and_login(client, "mp_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    reg = await client.post("/api/v1/publisher", json={"slug": "acme", "display_name": "Acme"}, headers=pub)
    assert reg.status_code == 201, reg.text
    return pub, other, buyer, admin


async def _listing(client, headers, slug="calc-helper", kind="agent", **extra):
    body = {"kind": kind, "slug": slug, "name": "Calc Helper", "summary": "Helps with maths",
            "category": "productivity", "tags": ["math"], **extra}
    response = await client.post("/api/v1/publisher/listings", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def _version(client, headers, listing_id, version="1.0.0", content=AGENT_CONTENT, caps=AGENT_CAPS, expect=201, **extra):
    response = await client.post(
        f"/api/v1/publisher/listings/{listing_id}/versions",
        json={"version": version, "capabilities": caps, "content": content, **extra}, headers=headers,
    )
    assert response.status_code == expect, response.text
    return response.json()


async def _publish(client, pub, admin, listing_id, **version_kwargs):
    version = await _version(client, pub, listing_id, **version_kwargs)
    submitted = await client.post(
        f"/api/v1/publisher/listings/{listing_id}/versions/{version['id']}/submit", headers=pub)
    assert submitted.status_code == 200, submitted.text
    review = await client.post(
        f"/api/v1/admin/marketplace/versions/{version['id']}/review", json={"approve": True}, headers=admin)
    assert review.status_code == 200, review.text
    return version


async def _install(client, headers, listing_id, caps=AGENT_CAPS, config=None, expect=201):
    response = await client.post(
        f"/api/v1/marketplace/listings/{listing_id}/install",
        json={"accept_capabilities": caps, "config": config or {}}, headers=headers)
    assert response.status_code == expect, response.text
    return response.json()


async def test_publish_lifecycle_validation_and_isolation(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    listing = await _listing(client, pub)
    lid = listing["id"]
    assert listing["status"] == "draft"

    # Validation: undeclared / unused capabilities, unknown tool, bad semver, extra fields.
    await _version(client, pub, lid, caps=[], expect=422)
    await _version(client, pub, lid, caps=AGENT_CAPS + ["network:evil.com"], expect=422)
    await _version(client, pub, lid, content={**AGENT_CONTENT, "allowed_tool_ids": ["rm_rf"]}, expect=422)
    await _version(client, pub, lid, content={**AGENT_CONTENT, "extra": 1}, expect=422)
    await _version(client, pub, lid, version="v1", expect=422)

    version = await _version(client, pub, lid)
    assert version["status"] == "draft" and version["risk_level"] == "low"
    # Only one open draft at a time; drafts are editable.
    await _version(client, pub, lid, version="1.0.1", expect=409)
    edited = await client.patch(f"/api/v1/publisher/listings/{lid}/versions/{version['id']}",
                                json={"changelog": "first"}, headers=pub)
    assert edited.status_code == 200 and edited.json()["changelog"] == "first"

    # Not visible, not installable before approval.
    assert (await client.get("/api/v1/marketplace/listings", headers=buyer)).json() == []
    await _install(client, buyer, lid, expect=404)

    # Other users cannot see or touch the publisher's resources (404, not 403).
    for call in (
        client.get(f"/api/v1/publisher/listings/{lid}", headers=other),
        client.patch(f"/api/v1/publisher/listings/{lid}", json={"name": "Hijack"}, headers=other),
        client.get(f"/api/v1/publisher/listings/{lid}/versions", headers=other),
        client.post(f"/api/v1/publisher/listings/{lid}/versions/{version['id']}/submit", headers=other),
        client.delete(f"/api/v1/publisher/listings/{lid}", headers=other),
    ):
        assert (await call).status_code == 404
    assert (await client.get("/api/v1/publisher/me", headers=other)).status_code == 404

    submitted = await client.post(f"/api/v1/publisher/listings/{lid}/versions/{version['id']}/submit", headers=pub)
    assert submitted.status_code == 200 and submitted.json()["content_hash"]
    # Submitted versions are immutable.
    assert (await client.patch(f"/api/v1/publisher/listings/{lid}/versions/{version['id']}",
                               json={"changelog": "x"}, headers=pub)).status_code == 409

    # Moderation needs the permission; a normal user cannot approve their own.
    for headers in (pub, buyer):
        assert (await client.get("/api/v1/admin/marketplace/queue", headers=headers)).status_code == 403
        assert (await client.post(f"/api/v1/admin/marketplace/versions/{version['id']}/review",
                                  json={"approve": True}, headers=headers)).status_code == 403
    queue = (await client.get("/api/v1/admin/marketplace/queue", headers=admin)).json()
    assert [q["version"]["id"] for q in queue] == [version["id"]]
    assert (await client.post(f"/api/v1/admin/marketplace/versions/{version['id']}/review",
                              json={"approve": False}, headers=admin)).status_code == 422  # note required
    approved = await client.post(f"/api/v1/admin/marketplace/versions/{version['id']}/review",
                                 json={"approve": True, "note": "ok"}, headers=admin)
    assert approved.json()["status"] == "approved"
    found = (await client.get("/api/v1/marketplace/listings", headers=buyer)).json()
    assert [l["slug"] for l in found] == ["calc-helper"] and found[0]["version"] == "1.0.0"
    assert found[0]["capabilities"] == AGENT_CAPS and found[0]["compatible"] is True

    # Audit trail for the publisher and the platform.
    history = (await client.get(f"/api/v1/publisher/listings/{lid}/history", headers=pub)).json()
    assert {e["action"] for e in history} >= {"created", "submitted", "approved"}
    audited = (await db_session.execute(text(
        "SELECT count(*) FROM audit_logs WHERE action IN ('marketplace.approved','marketplace.version_submitted')"
    ))).scalar_one()
    assert audited == 2
    # Slug uniqueness.
    dup = await client.post("/api/v1/publisher/listings", json={
        "kind": "agent", "slug": "calc-helper", "name": "Dup", "summary": "dup dup", "category": "x1"}, headers=pub)
    assert dup.status_code == 409


async def test_install_consent_materialization_and_lifecycle(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub))["id"]
    await _publish(client, pub, admin, lid)

    await _install(client, buyer, lid, caps=[], expect=422)                     # consent required
    await _install(client, buyer, lid, caps=["tool:calculator", "tool:web_read"], expect=422)
    await _install(client, buyer, lid, config={"api_key": "x"}, expect=422)     # secrets not in config
    install = await _install(client, buyer, lid, config={"region": "eu"})
    assert install["status"] == "enabled" and install["custom_agent_ref"].startswith("custom:")
    await _install(client, buyer, lid, expect=409)
    ref = install["custom_agent_ref"]

    agents = (await client.get("/api/v1/agents", headers=buyer)).json()
    assert any(a["agent_id"] == ref for a in agents)
    assert all(a["agent_id"] != ref for a in (await client.get("/api/v1/agents", headers=other)).json())
    assert (await client.get("/api/v1/marketplace/listings", headers=buyer)).json()[0]["installed"] is True
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).json()["install_count"] == 1

    # Another user cannot see or manage this install.
    iid = install["id"]
    for call in (client.get(f"/api/v1/marketplace/installs/{iid}", headers=other),
                 client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": False}, headers=other),
                 client.delete(f"/api/v1/marketplace/installs/{iid}", headers=other)):
        assert (await call).status_code == 404

    disabled = await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": False}, headers=buyer)
    assert disabled.json()["status"] == "disabled" and disabled.json()["custom_agent_ref"] is None
    assert all(a["agent_id"] != ref for a in (await client.get("/api/v1/agents", headers=buyer)).json())
    enabled = (await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": True}, headers=buyer)).json()
    assert enabled["status"] == "enabled" and enabled["custom_agent_ref"]
    cfg = (await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"config": {"region": "us"}}, headers=buyer)).json()
    assert cfg["config"] == {"region": "us"}

    assert (await client.delete(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).status_code == 204
    assert (await client.get("/api/v1/marketplace/installs", headers=buyer)).json() == []
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).json()["install_count"] == 0
    left = (await db_session.execute(text("SELECT count(*) FROM custom_agents WHERE name='Calc Helper'"))).scalar_one()
    assert left == 0


async def test_paid_listing_cannot_be_installed_but_is_listed(client, db_session):
    pub, _, buyer, admin = await _people(client, db_session)
    bad = await client.post("/api/v1/publisher/listings", json={
        "kind": "agent", "slug": "paid-one", "name": "Paid", "summary": "paid thing", "category": "pro",
        "pricing_model": "paid", "price_cents": 0}, headers=pub)
    assert bad.status_code == 422
    lid = (await _listing(client, pub, slug="paid-one", pricing_model="paid", price_cents=900))["id"]
    await _publish(client, pub, admin, lid)
    listed = (await client.get("/api/v1/marketplace/listings?pricing=paid", headers=buyer)).json()
    assert listed[0]["price_cents"] == 900 and listed[0]["currency"] == "USD"
    await _install(client, buyer, lid, expect=402)
    assert (await client.get("/api/v1/marketplace/listings?pricing=free", headers=buyer)).json() == []


async def test_versions_update_rollback_yank(client, db_session):
    pub, _, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub))["id"]
    v1 = await _publish(client, pub, admin, lid)
    install = await _install(client, buyer, lid)
    iid = install["id"]

    await _version(client, pub, lid, version="1.0.0", expect=409)          # not higher
    wider = {**AGENT_CONTENT, "allowed_tool_ids": ["calculator", "http_fetch"]}
    v2 = await _publish(client, pub, admin, lid, version="1.1.0", content=wider,
                        caps=["tool:calculator", "tool:http_fetch"])
    assert v2["risk_level"] == "high"
    view = (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()
    assert view["installed_version"] == "1.0.0" and view["published_version"] == "1.1.0" and view["update_available"]

    # Widened capabilities need fresh consent; the agent copy is unchanged until then.
    assert (await client.post(f"/api/v1/marketplace/installs/{iid}/update", json={}, headers=buyer)).status_code == 422
    ok = await client.post(f"/api/v1/marketplace/installs/{iid}/update",
                           json={"accept_capabilities": ["tool:calculator", "tool:http_fetch"]}, headers=buyer)
    assert ok.status_code == 200 and ok.json()["installed_version"] == "1.1.0"
    tools = (await db_session.execute(text("SELECT allowed_tool_ids FROM custom_agents WHERE name='Calc Helper'"))).scalar_one()
    assert sorted(tools) == ["calculator", "http_fetch"]

    # Rollback needs an approved version of one's own listing.
    rb = await client.post(f"/api/v1/publisher/listings/{lid}/rollback", json={"version_id": v1["id"]}, headers=pub)
    assert rb.status_code == 200 and rb.json()["published_version_id"] == v1["id"]
    assert (await client.post(f"/api/v1/publisher/listings/{lid}/rollback", json={"version_id": v1["id"]}, headers=pub)).status_code == 409
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).json()["version"] == "1.0.0"
    # Narrowing needs no new consent.
    down = await client.post(f"/api/v1/marketplace/installs/{iid}/update", json={}, headers=buyer)
    assert down.status_code == 200 and down.json()["installed_version"] == "1.0.0"

    # Yank the version the buyer runs: install suspended, agent gone, until update.
    yank = await client.post(f"/api/v1/publisher/listings/{lid}/versions/{v1['id']}/yank",
                             json={"note": "bad release"}, headers=pub)
    assert yank.status_code == 200 and yank.json()["status"] == "yanked"
    after = (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()
    assert after["status"] == "suspended" and after["custom_agent_ref"] is None
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).json()["version"] == "1.1.0"
    assert (await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": True}, headers=buyer)).status_code == 409
    back = await client.post(f"/api/v1/marketplace/installs/{iid}/update",
                             json={"accept_capabilities": ["tool:calculator", "tool:http_fetch"]}, headers=buyer)
    assert back.json()["status"] == "enabled" and back.json()["installed_version"] == "1.1.0"


async def test_moderation_suspend_restore_remove_and_publisher_controls(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub))["id"]
    await _publish(client, pub, admin, lid)
    install = await _install(client, buyer, lid)
    iid = install["id"]
    # A second install the user disabled themselves must stay disabled after restore.
    other_lid = (await _listing(client, pub, slug="second-one"))["id"]
    await _publish(client, pub, admin, other_lid)
    second = await _install(client, buyer, other_lid)
    await client.patch(f"/api/v1/marketplace/installs/{second['id']}", json={"enabled": False}, headers=buyer)

    assert (await client.post(f"/api/v1/admin/marketplace/listings/{lid}/suspend",
                              json={"note": "policy"}, headers=pub)).status_code == 403
    sus = await client.post(f"/api/v1/admin/marketplace/listings/{lid}/suspend", json={"note": "policy breach"}, headers=admin)
    assert sus.status_code == 200 and sus.json()["status"] == "suspended"
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).status_code == 404
    view = (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()
    assert view["status"] == "suspended" and view["custom_agent_ref"] is None
    assert (await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": True}, headers=buyer)).status_code == 409
    await _install(client, other, lid, expect=404)
    assert (await client.patch(f"/api/v1/publisher/listings/{lid}", json={"name": "Renamed"}, headers=pub)).status_code == 409

    restored = await client.post(f"/api/v1/admin/marketplace/listings/{lid}/restore", json={"note": "appeal ok"}, headers=admin)
    assert restored.json()["status"] == "published"
    assert (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()["status"] == "enabled"
    assert (await client.get(f"/api/v1/marketplace/installs/{second['id']}", headers=buyer)).json()["status"] == "disabled"

    # Publisher suspension hides and suspends everything; verification is surfaced.
    publishers = (await client.get("/api/v1/admin/marketplace/publishers", headers=admin)).json()
    pid = publishers[0]["id"]
    ver = await client.post(f"/api/v1/admin/marketplace/publishers/{pid}/verify", json={"note": "checked"}, headers=admin)
    assert ver.json()["verified"] is True
    only_verified = (await client.get("/api/v1/marketplace/listings?verified_only=true", headers=buyer)).json()
    assert only_verified and only_verified[0]["publisher"]["verified"] is True
    await client.post(f"/api/v1/admin/marketplace/publishers/{pid}/suspend", json={"note": "fraud"}, headers=admin)
    assert (await client.get("/api/v1/marketplace/listings", headers=buyer)).json() == []
    assert (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()["status"] == "suspended"
    assert (await client.post("/api/v1/publisher/listings", json={
        "kind": "agent", "slug": "new-one", "name": "New", "summary": "new thing", "category": "x1"}, headers=pub)).status_code == 409
    await client.post(f"/api/v1/admin/marketplace/publishers/{pid}/restore", json={"note": "cleared"}, headers=admin)
    assert (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()["status"] == "enabled"

    removed = await client.post(f"/api/v1/admin/marketplace/listings/{lid}/remove", json={"note": "malware"}, headers=admin)
    assert removed.json()["status"] == "removed"
    assert (await client.get("/api/v1/marketplace/listings", headers=buyer)).json() == [] or all(
        l["id"] != lid for l in (await client.get("/api/v1/marketplace/listings", headers=buyer)).json())
    assert (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).json()["status"] == "suspended"
    actions = [e["action"] for e in (await client.get(f"/api/v1/admin/marketplace/listings/{lid}/history", headers=admin)).json()]
    assert {"suspended", "restored", "removed", "approved"} <= set(actions)
    notes = (await client.get("/api/v1/notifications", headers=pub)).json()
    assert any("suspended" in str(n).lower() for n in (notes if isinstance(notes, list) else notes.get("items", [])))


async def test_reviews_ratings_search_and_categories(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    a = (await _listing(client, pub, slug="alpha-agent"))["id"]
    b = (await _listing(client, pub, slug="beta-agent", tags=["writing"]))["id"]
    await client.patch(f"/api/v1/publisher/listings/{b}", json={"category": "writing", "name": "Beta Writer"}, headers=pub)
    await _publish(client, pub, admin, a)
    await _publish(client, pub, admin, b)

    review = {"rating": 5, "body": "great"}
    assert (await client.put(f"/api/v1/marketplace/listings/{a}/review", json=review, headers=buyer)).status_code == 409  # not installed
    await _install(client, buyer, a)
    await _install(client, other, a)
    assert (await client.put(f"/api/v1/marketplace/listings/{a}/review", json={"rating": 6}, headers=buyer)).status_code == 422
    assert (await client.put(f"/api/v1/marketplace/listings/{a}/review", json=review, headers=pub)).status_code == 409  # own
    assert (await client.put(f"/api/v1/marketplace/listings/{a}/review", json=review, headers=buyer)).status_code == 200
    await client.put(f"/api/v1/marketplace/listings/{a}/review", json={"rating": 3, "body": "ok"}, headers=other)
    await client.put(f"/api/v1/marketplace/listings/{a}/review", json={"rating": 4, "body": "updated"}, headers=buyer)
    detail = (await client.get(f"/api/v1/marketplace/listings/{a}", headers=buyer)).json()
    assert detail["rating_count"] == 2 and detail["rating_average"] == 3.5
    reviews = (await client.get(f"/api/v1/marketplace/listings/{a}/reviews", headers=buyer)).json()
    assert {r["reviewer"] for r in reviews} == {"mp_buyer", "mp_other"}

    by_rating = (await client.get("/api/v1/marketplace/listings?sort=rating", headers=buyer)).json()
    assert [l["slug"] for l in by_rating][0] == "alpha-agent"
    assert [l["slug"] for l in (await client.get("/api/v1/marketplace/listings?min_rating=4", headers=buyer)).json()] == []
    assert [l["slug"] for l in (await client.get("/api/v1/marketplace/listings?q=writer", headers=buyer)).json()] == ["beta-agent"]
    assert [l["slug"] for l in (await client.get("/api/v1/marketplace/listings?tag=writing", headers=buyer)).json()] == ["beta-agent"]
    assert [l["slug"] for l in (await client.get("/api/v1/marketplace/listings?category=writing", headers=buyer)).json()] == ["beta-agent"]
    assert (await client.get("/api/v1/marketplace/listings?q=%25", headers=buyer)).json() == []  # wildcard escaped
    assert (await client.get("/api/v1/marketplace/listings?kind=tool", headers=buyer)).json() == []
    cats = {c["category"]: c["count"] for c in (await client.get("/api/v1/marketplace/categories", headers=buyer)).json()}
    assert cats == {"productivity": 1, "writing": 1}

    assert (await client.delete(f"/api/v1/marketplace/listings/{a}/review", headers=buyer)).status_code == 204
    assert (await client.get(f"/api/v1/marketplace/listings/{a}", headers=buyer)).json()["rating_average"] == 3.0


async def test_workflow_template_and_tool_kinds(client, db_session):
    pub, _, buyer, admin = await _people(client, db_session)
    definition = {"steps": [{"id": "s1", "name": "S1", "agent_id": "general_agent", "prompt": "Summarise {{input}}"}]}
    lid = (await _listing(client, pub, slug="sum-flow", kind="workflow_template"))["id"]
    await _version(client, pub, lid, content={"definition": definition}, caps=[], expect=422)
    await _version(client, pub, lid, content={"definition": {"steps": [{**definition["steps"][0], "agent_id": "custom:5"}]}},
                   caps=["agent:custom:5"], expect=422)
    await _publish(client, pub, admin, lid, content={"definition": definition}, caps=["agent:general_agent"])
    install = await _install(client, buyer, lid, caps=["agent:general_agent"])
    assert install["workflow_id"]
    wf = (await client.get(f"/api/v1/workflows/{install['workflow_id']}", headers=buyer))
    assert wf.status_code == 200 and wf.json()["name"] == "Calc Helper"
    off = await client.patch(f"/api/v1/marketplace/installs/{install['id']}", json={"enabled": False}, headers=buyer)
    assert off.status_code == 200
    enabled = (await db_session.execute(text("SELECT is_enabled FROM workflows WHERE id=:i"), {"i": install["workflow_id"]})).scalar_one()
    assert enabled is False

    # Tool packages: sandbox runtime only; the platform never runs the code in-process.
    tid = (await _listing(client, pub, slug="word-count", kind="tool"))["id"]
    tool = {"runtime": "sandbox", "language": "python", "description": "counts", "code": "print(1)"}
    await _version(client, pub, tid, content={**tool, "runtime": "inline"}, caps=["sandbox:execute"], expect=422)
    await _version(client, pub, tid, content={**tool, "language": "bash"}, caps=["sandbox:execute"], expect=422)
    await _version(client, pub, tid, content={**tool, "code": "x" * 40000}, caps=["sandbox:execute"], expect=422)
    v = await _version(client, pub, tid, content=tool, caps=["sandbox:execute"])
    assert v["risk_level"] == "high"


class _FakeHttp:
    def __init__(self):
        self.calls = []
        self.responses = []

    async def __call__(self, method, url, *, headers=None, form=None):
        self.calls.append((method, url, headers, form))
        return self.responses.pop(0)


async def test_integration_credentials_oauth_and_health(client, db_session, monkeypatch):
    pub, other, buyer, admin = await _people(client, db_session)
    fake = _FakeHttp()
    monkeypatch.setattr(safe_http, "request", fake)

    # Unsafe connector definitions are rejected at validation.
    lid = (await _listing(client, pub, slug="svc-connect", kind="integration"))["id"]
    for url in ("http://api.example-service.com", "https://127.0.0.1/x", "https://localhost/x", "https://svc.com:8443"):
        await _version(client, pub, lid, content={**INTEGRATION_CONTENT, "base_url": url}, caps=INTEGRATION_CAPS, expect=422)
    await _publish(client, pub, admin, lid, content=INTEGRATION_CONTENT, caps=INTEGRATION_CAPS)
    install = await _install(client, buyer, lid, caps=INTEGRATION_CAPS)
    iid = install["id"]

    # Health requires credentials; credentials are write-only and isolated.
    assert (await client.post(f"/api/v1/integrations/{iid}/health", headers=buyer)).status_code == 409
    secret = "sk-test-SUPERSECRET-1234"
    assert (await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": "short"}, headers=buyer)).status_code == 422
    stored = await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": secret}, headers=buyer)
    assert stored.status_code == 200 and stored.json()["connected"] and stored.json()["hint"] == "…1234"
    assert secret not in stored.text
    row = (await db_session.execute(text("SELECT ciphertext FROM marketplace_integration_credentials"))).scalar_one()
    assert "SUPERSECRET" not in row and row.startswith("gAAAA")
    for headers in (other, pub):
        assert (await client.get(f"/api/v1/integrations/{iid}", headers=headers)).status_code == 404
        assert (await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": secret}, headers=headers)).status_code == 404
    assert secret not in (await client.get(f"/api/v1/marketplace/installs/{iid}", headers=buyer)).text

    fake.responses = [safe_http.HttpResult(200, "ok")]
    healthy = (await client.post(f"/api/v1/integrations/{iid}/health", headers=buyer)).json()
    assert healthy["health_status"] == "healthy"
    method, url, headers, _ = fake.calls[-1]
    assert (method, url, headers["X-Api-Key"]) == ("GET", "https://api.example-service.com/v1/ping", secret)
    fake.responses = [safe_http.HttpResult(503, "down")]
    assert (await client.post(f"/api/v1/integrations/{iid}/health", headers=buyer)).json()["health_status"] == "unhealthy"
    fake.responses = [safe_http.ConnectorHttpError("The service could not be reached")]
    async def boom(*a, **k):
        raise safe_http.ConnectorHttpError("The service could not be reached")
    monkeypatch.setattr(safe_http, "request", boom)
    down = (await client.post(f"/api/v1/integrations/{iid}/health", headers=buyer)).json()
    assert down["health_status"] == "unhealthy" and "reached" in down["health_detail"]

    # Disabled installs cannot be used; deleting credentials disconnects.
    assert (await client.delete(f"/api/v1/integrations/{iid}/credentials", headers=buyer)).status_code == 204
    assert (await client.get(f"/api/v1/integrations/{iid}", headers=buyer)).json()["connected"] is False
    await client.patch(f"/api/v1/marketplace/installs/{iid}", json={"enabled": False}, headers=buyer)
    assert (await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": secret}, headers=buyer)).status_code == 409

    # OAuth 2.0 authorisation-code flow.
    monkeypatch.setattr(safe_http, "request", fake)
    oid = (await _listing(client, pub, slug="oauth-connect", kind="integration"))["id"]
    caps = sorted(set(OAUTH_CAPS))
    await _publish(client, pub, admin, oid, content=OAUTH_CONTENT, caps=caps)
    oauth_install = await _install(client, buyer, oid, caps=caps)
    oi = oauth_install["id"]
    redirect = "https://app.example.org/cb"
    assert (await client.post(f"/api/v1/integrations/{oi}/oauth/start", json={"redirect_uri": redirect}, headers=buyer)).status_code == 409
    await client.put(f"/api/v1/integrations/{oi}/credentials", json={"client_id": "cid", "client_secret": "csecret-value"}, headers=buyer)
    assert (await client.put(f"/api/v1/integrations/{oi}/credentials", json={"api_key": "abcdefgh1"}, headers=buyer)).status_code == 422
    started = (await client.post(f"/api/v1/integrations/{oi}/oauth/start", json={"redirect_uri": redirect}, headers=buyer)).json()
    url = started["authorize_url"]
    assert url.startswith("https://auth.oauth-service.com/authorize?") and "client_id=cid" in url and "csecret" not in url
    state = url.split("state=")[1].split("&")[0]
    cb = {"code": "authcode", "state": state, "redirect_uri": redirect}
    assert (await client.post(f"/api/v1/integrations/{oi}/oauth/callback", json={**cb, "state": state[:-2] + "xx"}, headers=buyer)).status_code == 422
    assert (await client.post(f"/api/v1/integrations/{oi}/oauth/callback", json={**cb, "redirect_uri": "https://evil.example/cb"}, headers=buyer)).status_code == 422
    assert (await client.post(f"/api/v1/integrations/{oi}/oauth/callback", json=cb, headers=other)).status_code == 404
    fake.responses = [safe_http.HttpResult(200, '{"access_token":"at-123456789","refresh_token":"rt-1","expires_in":3600}')]
    done = await client.post(f"/api/v1/integrations/{oi}/oauth/callback", json=cb, headers=buyer)
    assert done.status_code == 200 and done.json()["connected"] and "at-123456789" not in done.text
    form = fake.calls[-1][3]
    assert form["grant_type"] == "authorization_code" and form["code"] == "authcode" and form["client_secret"] == "csecret-value"
    fake.responses = [safe_http.HttpResult(200, "{}")]
    assert (await client.post(f"/api/v1/integrations/{oi}/health", headers=buyer)).json()["health_status"] == "healthy"
    assert fake.calls[-1][2]["Authorization"] == "Bearer at-123456789"
    fake.responses = [safe_http.HttpResult(400, '{"error":"invalid_grant","echo":"csecret-value"}')]
    bad = await client.post(f"/api/v1/integrations/{oi}/oauth/callback", json=cb, headers=buyer)
    assert bad.status_code == 409 and "csecret-value" not in bad.text


async def test_analytics_and_api_key_surface(client, db_session):
    pub, _, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub))["id"]
    await _publish(client, pub, admin, lid)
    install = await _install(client, buyer, lid)
    await client.delete(f"/api/v1/marketplace/installs/{install['id']}", headers=buyer)
    await _install(client, buyer, lid)
    data = (await client.get("/api/v1/publisher/analytics", headers=pub)).json()
    row = data["listings"][0]
    assert row["active_installs"] == 1 and row["usage_30d"] == {"install": 2, "uninstall": 1}
    assert sum(d["units"] for d in data["daily_usage_30d"]) == 3
    assert (await client.get("/api/v1/publisher/analytics", headers=buyer)).status_code == 404

    # API keys reach discovery/install via the agents scope but never
    # publisher, admin or credential endpoints.
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["agents:read", "agents:write"]}, headers=buyer))
    assert key.status_code in (200, 201), key.text
    secret = key.json().get("key") or key.json().get("secret") or key.json().get("api_key")
    kh = {"Authorization": f"Bearer {secret}"}
    assert (await client.get("/api/v1/marketplace/listings", headers=kh)).status_code == 200
    for path in ("/api/v1/publisher/me", "/api/v1/admin/marketplace/queue", "/api/v1/integrations/1"):
        assert (await client.get(path, headers=kh)).status_code in (401, 403)


async def test_agent_run_is_attributed_to_publisher(client, db_session):
    from app.services.marketplace_install_service import MarketplaceInstallService

    pub, _, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub))["id"]
    await _publish(client, pub, admin, lid)
    install = await _install(client, buyer, lid)
    buyer_id = await user_id_of(client, buyer)
    service = MarketplaceInstallService(db_session)
    await service.record_agent_run(buyer_id, install["custom_agent_ref"])
    await service.record_agent_run(buyer_id, "general_agent")          # built-in: ignored
    await service.record_agent_run(buyer_id + 1, install["custom_agent_ref"])  # not the owner: ignored
    await db_session.commit()
    usage = (await client.get("/api/v1/publisher/analytics", headers=pub)).json()["listings"][0]["usage_30d"]
    assert usage == {"install": 1, "agent_run": 1}


TOOL = {"runtime": "sandbox", "language": "python", "description": "echo", "code": "print('hi')",
        "input_schema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}}


async def test_tool_package_invocation_runs_in_sandbox(client, db_session):
    from tests.platform_helpers import create_project

    pub, other, buyer, admin = await _people(client, db_session)
    tid = (await _listing(client, pub, slug="echo-tool", kind="tool"))["id"]
    await _publish(client, pub, admin, tid, content=TOOL, caps=["sandbox:execute"])
    # Consent to sandbox execution is required to install.
    await _install(client, buyer, tid, caps=[], expect=422)
    install = await _install(client, buyer, tid, caps=["sandbox:execute"])
    url = f"/api/v1/marketplace/installs/{install['id']}/invoke"
    project = await create_project(client, buyer)

    # Input is validated against the package schema; the project must be the caller's.
    assert (await client.post(url, json={"project_id": project, "input": {}}, headers=buyer)).status_code == 422
    assert (await client.post(url, json={"project_id": project, "input": {"text": 5}}, headers=buyer)).status_code == 422
    other_project = await create_project(client, other)
    assert (await client.post(url, json={"project_id": other_project, "input": {"text": "x"}}, headers=buyer)).status_code == 404
    # Other users cannot invoke someone else's install.
    assert (await client.post(url, json={"project_id": other_project, "input": {"text": "x"}}, headers=other)).status_code == 404

    ok = await client.post(url, json={"project_id": project, "input": {"text": "hello"}}, headers=buyer)
    assert ok.status_code == 202, ok.text
    sandbox = (await db_session.execute(
        text("SELECT runtime, files, environment, user_id, project_id, status FROM sandboxes WHERE id=:i"),
        {"i": ok.json()["sandbox_id"]})).one()
    assert sandbox.runtime == "python" and sandbox.status == "queued" and sandbox.project_id == project
    assert set(sandbox.files) == {"tool.py", "input.json"} and "TOOL_INPUT_FILE" in sandbox.environment
    usage = (await db_session.execute(text("SELECT count(*) FROM marketplace_usage_events WHERE event='tool_run'"))).scalar_one()
    assert usage == 1
    queued = (await db_session.execute(text("SELECT count(*) FROM outbox WHERE sandbox_id=:i"), {"i": ok.json()["sandbox_id"]})).scalar_one()
    assert queued == 1

    # A disabled install cannot run.
    await client.patch(f"/api/v1/marketplace/installs/{install['id']}", json={"enabled": False}, headers=buyer)
    assert (await client.post(url, json={"project_id": project, "input": {"text": "x"}}, headers=buyer)).status_code == 409


def test_tool_input_validation_rules():
    from app.core.exceptions import ValidationAppError
    from app.services.marketplace_tool_service import validate_input

    schema = {"required": ["n"], "properties": {"n": {"type": "integer"}, "f": {"type": "boolean"}}}
    assert validate_input(schema, {"n": 3, "f": True}) == {"n": 3, "f": True}
    for bad in ([], "x", {}, {"n": True}, {"n": 1.5}, {"n": 1, "f": 1}, {"n": 1, "pad": "x" * 70000}):
        with pytest.raises(ValidationAppError):
            validate_input(schema, bad)


async def test_scheduled_integration_health_sweep(client, db_session, monkeypatch):
    from contextlib import asynccontextmanager

    from app.services import integration_service
    from app.services.integration_service import run_due_health_checks

    @asynccontextmanager
    async def shared_session():  # worker sessions cannot see the test's open transaction
        yield db_session
    monkeypatch.setattr(integration_service, "new_worker_session_context", shared_session)

    pub, _, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub, slug="svc-sweep", kind="integration"))["id"]
    await _publish(client, pub, admin, lid, content=INTEGRATION_CONTENT, caps=INTEGRATION_CAPS)
    install = await _install(client, buyer, lid, caps=INTEGRATION_CAPS)
    iid = install["id"]
    await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": "sk-test-SWEEPKEY-9999"}, headers=buyer)
    await db_session.commit()

    async def ok(*a, **k):
        return safe_http.HttpResult(200, "ok")
    monkeypatch.setattr(safe_http, "request", ok)
    assert await run_due_health_checks(900) == 1
    assert (await client.get(f"/api/v1/integrations/{iid}", headers=buyer)).json()["health_status"] == "healthy"
    # Fresh result: not due again until the interval passes.
    assert await run_due_health_checks(900) == 0

    # Credentials removed: the sweep records unhealthy instead of failing.
    await client.delete(f"/api/v1/integrations/{iid}/credentials", headers=buyer)
    await db_session.commit()
    assert await run_due_health_checks(0) == 1
    status = (await client.get(f"/api/v1/integrations/{iid}", headers=buyer)).json()
    assert status["health_status"] == "unhealthy" and status["health_detail"]
