"""Agent marketplace completion: visibility, prompt privacy, install
configuration, version pinning, publisher profiles and review reports."""
from tests.api.test_marketplace_ecosystem import _install, _listing, _people, _publish
from tests.platform_helpers import register_and_login

SECRET_PROMPT = "You are a careful calculation helper agent. SECRET-PUBLISHER-PROMPT."
CONFIGURED = {
    "system_prompt": SECRET_PROMPT,
    "allowed_tool_ids": ["calculator"],
    "skills": ["Arithmetic"],
    "model_requirements": {"requires_tool_calling": True},
    "config_schema": [
        {"key": "units", "label": "Preferred units", "type": "enum", "options": ["metric", "imperial"],
         "required": True},
        {"key": "precision", "label": "Decimal places", "type": "number", "default": 2},
    ],
}
CAPS = ["tool:calculator"]


async def test_visibility_prompt_privacy_config_and_pinning(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub, visibility="unlisted"))["id"]
    await _publish(client, pub, admin, lid, content=CONFIGURED, caps=CAPS)

    # Unlisted: not searchable, not reachable by id, reachable by slug.
    assert (await client.get("/api/v1/marketplace/listings", headers=buyer)).json() == []
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).status_code == 404
    detail = (await client.get("/api/v1/marketplace/listings/by-slug/calc-helper", headers=buyer)).json()
    assert detail["visibility"] == "unlisted"
    assert "system_prompt" not in detail["content"] and detail["content"]["skills"] == ["Arithmetic"]
    assert SECRET_PROMPT not in str(detail)
    # The publisher still sees their own prompt.
    own = (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=pub)).json()
    assert own["content"]["system_prompt"] == SECRET_PROMPT

    # Config is validated against the schema; defaults fill in.
    await _install(client, buyer, lid, caps=CAPS, config={}, expect=422)
    await _install(client, buyer, lid, caps=CAPS, config={"units": "kelvin"}, expect=422)
    await _install(client, buyer, lid, caps=CAPS, config={"units": "metric", "x": 1}, expect=422)
    install = await _install(client, buyer, lid, caps=CAPS, config={"units": "metric"})
    assert install["config"] == {"units": "metric", "precision": 2}
    assert [f["key"] for f in install["config_schema"]] == ["units", "precision"]

    # The installed agent hides the prompt and is not editable outside the install.
    agent_id = int(install["custom_agent_ref"].split(":")[1])
    agent = (await client.get(f"/api/v1/agents/custom/{agent_id}", headers=buyer)).json()
    assert agent["marketplace_managed"] is True and agent["system_prompt"] == ""
    assert (await client.patch(f"/api/v1/agents/custom/{agent_id}", json={"name": "Mine"}, headers=buyer)).status_code == 409
    assert (await client.delete(f"/api/v1/agents/custom/{agent_id}", headers=buyer)).status_code == 409

    # Reconfiguring re-renders the agent's prompt from the schema labels.
    patched = await client.patch(f"/api/v1/marketplace/installs/{install['id']}",
                                 json={"config": {"units": "imperial", "precision": 4}}, headers=buyer)
    assert patched.status_code == 200, patched.text
    from sqlalchemy import text

    prompt = (await db_session.execute(text("SELECT system_prompt FROM custom_agents WHERE id = :i"),
                                       {"i": agent_id})).scalar_one()
    assert "Preferred units: imperial" in prompt and "Decimal places: 4" in prompt

    # New version released; the install stays pinned until updated, and can roll back.
    await _publish(client, pub, admin, lid, version="1.1.0", content=CONFIGURED, caps=CAPS)
    view = (await client.get(f"/api/v1/marketplace/installs/{install['id']}", headers=buyer)).json()
    assert view["installed_version"] == "1.0.0" and view["update_available"]
    assert view["available_versions"] == ["1.1.0", "1.0.0"]
    up = await client.post(f"/api/v1/marketplace/installs/{install['id']}/update", json={}, headers=buyer)
    assert up.status_code == 200 and up.json()["installed_version"] == "1.1.0"
    back = await client.post(f"/api/v1/marketplace/installs/{install['id']}/update",
                             json={"version": "1.0.0"}, headers=buyer)
    assert back.status_code == 200 and back.json()["installed_version"] == "1.0.0"
    assert (await client.post(f"/api/v1/marketplace/installs/{install['id']}/update",
                              json={"version": "9.9.9"}, headers=buyer)).status_code == 404

    # Private: invisible and uninstallable for everyone but the publisher.
    changed = await client.patch(f"/api/v1/publisher/listings/{lid}", json={"visibility": "private"}, headers=pub)
    assert changed.status_code == 200 and changed.json()["visibility"] == "private"
    assert (await client.get("/api/v1/marketplace/listings/by-slug/calc-helper", headers=other)).status_code == 404
    await _install(client, other, lid, caps=CAPS, config={"units": "metric"}, expect=404)
    assert (await client.get("/api/v1/marketplace/listings/by-slug/calc-helper", headers=pub)).status_code == 200


async def test_publisher_profile_and_review_reports(client, db_session):
    pub, other, buyer, admin = await _people(client, db_session)
    await client.patch("/api/v1/publisher/me", json={"bio": "We build maths agents."}, headers=pub)
    lid = (await _listing(client, pub))["id"]
    await _publish(client, pub, admin, lid)
    await _install(client, buyer, lid)
    review = (await client.put(f"/api/v1/marketplace/listings/{lid}/review",
                               json={"rating": 1, "body": "spam spam"}, headers=buyer)).json()
    assert review["own"] is True

    profile = (await client.get("/api/v1/marketplace/publishers/acme", headers=other)).json()
    assert profile["bio"] == "We build maths agents." and profile["listing_count"] == 1
    assert profile["rating_count"] == 1

    url = f"/api/v1/marketplace/listings/{lid}/reviews/{review['id']}/report"
    assert (await client.post(url, json={"reason": "mine"}, headers=buyer)).status_code == 409
    assert (await client.post(url, json={"reason": "spam"}, headers=other)).status_code == 204
    assert (await client.post(url, json={"reason": "again"}, headers=other)).status_code == 409
    assert (await client.post(url, json={"reason": "bury"}, headers=pub)).status_code == 409
    for reporter in (admin, await register_and_login(client, "mp_rep1")):
        assert (await client.post(url, json={"reason": "spam"}, headers=reporter)).status_code == 204

    # Hidden after three distinct reports: gone for others, still visible to its author.
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}/reviews", headers=other)).json() == []
    assert len((await client.get(f"/api/v1/marketplace/listings/{lid}/reviews", headers=buyer)).json()) == 1
    assert (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=other)).json()["rating_count"] == 0

    reported = (await client.get("/api/v1/admin/marketplace/reviews/reported", headers=admin)).json()
    assert reported[0]["hidden"] and reported[0]["report_count"] == 3
    assert (await client.get("/api/v1/admin/marketplace/reviews/reported", headers=other)).status_code == 403
    assert (await client.post(f"/api/v1/admin/marketplace/reviews/{review['id']}/restore",
                              headers=admin)).status_code == 204
    assert len((await client.get(f"/api/v1/marketplace/listings/{lid}/reviews", headers=other)).json()) == 1
