"""Custom agents, marketplace publication/moderation and installs."""
from tests.platform_helpers import make_admin, register_and_login, user_id_of

BODY = {
    "name": "Helper",
    "description": "Helps",
    "system_prompt": "You are a careful helper agent.",
    "allowed_tool_ids": ["calculator", "current_datetime"],
}


async def _setup(client, db_session):
    author = await register_and_login(client, "mk_author")
    other = await register_and_login(client, "mk_other")
    admin = await register_and_login(client, "mk_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    return author, other, admin


async def test_custom_agent_validation_and_privacy(client, db_session):
    author, other, _ = await _setup(client, db_session)
    bad_tool = await client.post(
        "/api/v1/agents/custom", json={**BODY, "allowed_tool_ids": ["rm_rf"]}, headers=author
    )
    assert bad_tool.status_code == 422
    bad_model = await client.post(
        "/api/v1/agents/custom", json={**BODY, "default_model": "nope/none"}, headers=author
    )
    assert bad_model.status_code == 422
    assert (
        await client.post("/api/v1/agents/custom", json={**BODY, "system_prompt": "short"}, headers=author)
    ).status_code == 422

    agent = (await client.post("/api/v1/agents/custom", json=BODY, headers=author)).json()
    assert agent["visibility"] == "private" and agent["agent_ref"] == f"custom:{agent['id']}"
    assert agent["allowed_tool_ids"] == ["calculator", "current_datetime"]

    for call in (
        client.get(f"/api/v1/agents/custom/{agent['id']}", headers=other),
        client.patch(f"/api/v1/agents/custom/{agent['id']}", json={"name": "x1"}, headers=other),
        client.delete(f"/api/v1/agents/custom/{agent['id']}", headers=other),
        client.post(f"/api/v1/agents/custom/{agent['id']}/publish", headers=other),
        client.post(f"/api/v1/marketplace/agents/{agent['id']}/install", headers=other),
    ):
        assert (await call).status_code == 404
    mine = (await client.get("/api/v1/agents", headers=author)).json()
    assert any(a["agent_id"] == agent["agent_ref"] and a["source"] == "custom" for a in mine)
    theirs = (await client.get("/api/v1/agents", headers=other)).json()
    assert all(a["source"] == "builtin" for a in theirs)


async def test_publication_requires_moderation_and_reedit_requires_rereview(client, db_session):
    author, other, admin = await _setup(client, db_session)
    agent = (await client.post("/api/v1/agents/custom", json=BODY, headers=author)).json()
    aid = agent["id"]

    published = (await client.post(f"/api/v1/agents/custom/{aid}/publish", headers=author)).json()
    assert published["review_status"] == "pending"
    assert (await client.get("/api/v1/marketplace/agents", headers=other)).json() == []
    assert (await client.post(f"/api/v1/marketplace/agents/{aid}/install", headers=other)).status_code == 404

    assert (await client.get("/api/v1/agents/moderation/pending", headers=author)).status_code == 403
    pending = (await client.get("/api/v1/agents/moderation/pending", headers=admin)).json()
    assert [a["id"] for a in pending] == [aid]
    approved = await client.post(
        f"/api/v1/agents/moderation/{aid}/review", json={"approve": True, "note": "ok"}, headers=admin
    )
    assert approved.json()["review_status"] == "approved"
    assert (
        await client.post(f"/api/v1/agents/moderation/{aid}/review", json={"approve": False}, headers=admin)
    ).status_code == 409
    notes = (await client.get("/api/v1/notifications", headers=author)).json()
    assert notes[0]["kind"] == "agent.reviewed"

    listing = (await client.get("/api/v1/marketplace/agents", headers=other)).json()
    assert len(listing) == 1 and listing[0]["installed"] is False
    assert "system_prompt" not in listing[0]

    installed = await client.post(f"/api/v1/marketplace/agents/{aid}/install", headers=other)
    assert installed.status_code == 200 and installed.json()["install_count"] == 1
    again = await client.post(f"/api/v1/marketplace/agents/{aid}/install", headers=other)
    assert again.json()["install_count"] == 1
    assert (
        await client.post(f"/api/v1/marketplace/agents/{aid}/install", headers=author)
    ).status_code == 409
    assert any(a["source"] == "installed" for a in (await client.get("/api/v1/agents", headers=other)).json())

    edited = await client.patch(
        f"/api/v1/agents/custom/{aid}", json={"allowed_tool_ids": ["calculator"]}, headers=author
    )
    assert edited.json()["review_status"] == "pending"
    assert (await client.get("/api/v1/marketplace/agents", headers=other)).json() == []
    await client.post(f"/api/v1/agents/moderation/{aid}/review", json={"approve": True}, headers=admin)
    renamed = await client.patch(f"/api/v1/agents/custom/{aid}", json={"description": "new text"}, headers=author)
    assert renamed.json()["review_status"] == "approved"

    assert (await client.delete(f"/api/v1/marketplace/agents/{aid}/install", headers=other)).status_code == 204
    assert (await client.delete(f"/api/v1/marketplace/agents/{aid}/install", headers=other)).status_code == 404
    refreshed = (await client.get("/api/v1/marketplace/agents", headers=other)).json()
    assert refreshed[0]["install_count"] == 0


async def test_rejection_and_unpublish(client, db_session):
    author, other, admin = await _setup(client, db_session)
    aid = (await client.post("/api/v1/agents/custom", json=BODY, headers=author)).json()["id"]
    await client.post(f"/api/v1/agents/custom/{aid}/publish", headers=author)
    rejected = await client.post(
        f"/api/v1/agents/moderation/{aid}/review", json={"approve": False, "note": "unsafe"}, headers=admin
    )
    assert rejected.json()["review_status"] == "rejected"
    assert (await client.get("/api/v1/marketplace/agents", headers=other)).json() == []
    back = await client.post(f"/api/v1/agents/custom/{aid}/unpublish", headers=author)
    assert back.json()["visibility"] == "private" and back.json()["review_status"] == "none"


async def test_tool_catalog_lists_risk_and_approval(client):
    headers = await register_and_login(client, "mk_tools")
    tools = {t["tool_id"]: t for t in (await client.get("/api/v1/tools", headers=headers)).json()}
    assert tools["http_fetch"]["requires_approval"] is True and tools["http_fetch"]["risk_level"] == "high"
    assert tools["calculator"]["requires_approval"] is False
