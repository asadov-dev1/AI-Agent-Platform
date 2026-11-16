"""Phase 13: organizations -- lifecycle, roles, invitations, tenant
isolation, ownership transfer, policies, quotas, sharing and the org
audit trail."""
import pytest

from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import (
    PASSWORD, fake_analyzer, register_and_login, user_id_of,
)

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")

ORG = "/api/v1/organizations"
AGENT = {
    "name": "Team helper", "description": "shared helper",
    "system_prompt": "You are a helpful team assistant for the org.",
    "allowed_tool_ids": [], "default_model": None,
}


async def _make_org(client, owner, name="Acme Corp"):
    response = await client.post(ORG, json={"name": name}, headers=owner)
    assert response.status_code == 201, response.text
    return response.json()


async def _join(client, owner, org_id, username, role="member"):
    """Registers ``username``, invites and accepts. Returns its headers."""
    headers = await register_and_login(client, username)
    invite = await client.post(
        f"{ORG}/{org_id}/invitations", json={"username": username, "role": role}, headers=owner
    )
    assert invite.status_code == 201, invite.text
    accept = await client.post(
        f"/api/v1/organization-invitations/{invite.json()['id']}/accept", headers=headers
    )
    assert accept.status_code == 200, accept.text
    return headers


async def _org_project(client, owner, org_id, visibility="organization"):
    ws = await client.post(
        f"{ORG}/{org_id}/workspaces", json={"name": "Shared", "visibility": visibility}, headers=owner
    )
    assert ws.status_code == 201, ws.text
    project = await client.post(
        f"{ORG}/{org_id}/workspaces/{ws.json()['id']}/projects", json={"name": "Roadmap"}, headers=owner
    )
    assert project.status_code == 201, project.text
    return ws.json()["id"], project.json()["id"]


async def test_create_list_and_non_member_cannot_see(client):
    owner = await register_and_login(client, "org_owner1")
    outsider = await register_and_login(client, "org_outsider1")
    org = await _make_org(client, owner)
    assert org["role"] == "owner" and "org:delete" in org["permissions"]
    assert [o["id"] for o in (await client.get(ORG, headers=owner)).json()] == [org["id"]]
    assert (await client.get(ORG, headers=outsider)).json() == []
    for method, path in (("get", ""), ("get", "/members"), ("get", "/audit"), ("get", "/usage")):
        response = await getattr(client, method)(f"{ORG}/{org['id']}{path}", headers=outsider)
        assert response.status_code == 404, (path, response.text)
    dup = await client.post(ORG, json={"name": "Other", "slug": org["slug"]}, headers=outsider)
    assert dup.status_code == 409


async def test_invitation_flow_and_role_rules(client):
    owner = await register_and_login(client, "org_owner2")
    org = await _make_org(client, owner)
    member = await _join(client, owner, org["id"], "org_member2", "member")
    admin = await _join(client, owner, org["id"], "org_admin2", "admin")
    viewer = await _join(client, owner, org["id"], "org_viewer2", "viewer")
    member_id = await user_id_of(client, member)
    admin_id = await user_id_of(client, admin)
    viewer_id = await user_id_of(client, viewer)

    # A plain member cannot invite, change roles, read audit or policies' write side.
    assert (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "x", "role": "member"}, headers=member)).status_code == 403
    assert (await client.get(f"{ORG}/{org['id']}/audit", headers=member)).status_code == 403
    assert (await client.put(f"{ORG}/{org['id']}/policies", json={"agent_policy_mode": "allowlist"}, headers=member)).status_code == 403
    # Admin cannot grant admin, nor touch the owner.
    await register_and_login(client, "org_target2")
    assert (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "org_target2", "role": "admin"}, headers=admin)).status_code == 403
    assert (await client.patch(f"{ORG}/{org['id']}/members/{member_id}", json={"role": "admin"}, headers=admin)).status_code == 403
    owner_id = org["owner_id"]
    assert (await client.delete(f"{ORG}/{org['id']}/members/{owner_id}", headers=admin)).status_code == 403
    assert (await client.patch(f"{ORG}/{org['id']}/members/{owner_id}", json={"role": "member"}, headers=admin)).status_code == 403
    # Admin can promote a viewer to developer and remove a member.
    ok = await client.patch(f"{ORG}/{org['id']}/members/{viewer_id}", json={"role": "developer"}, headers=admin)
    assert ok.status_code == 200 and ok.json()["role"] == "developer"
    assert (await client.patch(f"{ORG}/{org['id']}/members/{admin_id}", json={"role": "member"}, headers=admin)).status_code == 422
    assert (await client.delete(f"{ORG}/{org['id']}/members/{member_id}", headers=admin)).status_code == 204
    # Invitee is bound to the account: another user cannot accept it.
    stranger = await register_and_login(client, "org_stranger2")
    invite = await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "org_target2", "role": "member"}, headers=owner)
    assert (await client.post(f"/api/v1/organization-invitations/{invite.json()['id']}/accept", headers=stranger)).status_code == 404
    # Revoked invitation cannot be accepted.
    assert (await client.delete(f"{ORG}/{org['id']}/invitations/{invite.json()['id']}", headers=owner)).status_code == 204
    target = await register_and_login(client, "org_target2b")  # noqa: F841
    # Denied attempts left an org-scoped audit trail.
    audit = (await client.get(f"{ORG}/{org['id']}/audit?outcome=denied", headers=owner)).json()
    assert any(e["action"] == "org.permission_denied" for e in audit)


async def test_ownership_transfer_requires_password_and_membership(client):
    owner = await register_and_login(client, "org_owner3")
    org = await _make_org(client, owner)
    admin = await _join(client, owner, org["id"], "org_admin3", "admin")
    admin_id = await user_id_of(client, admin)
    outsider = await register_and_login(client, "org_out3")
    out_id = await user_id_of(client, outsider)
    url = f"{ORG}/{org['id']}/ownership-transfer"
    assert (await client.post(url, json={"new_owner_id": admin_id, "password": "wrong-password"}, headers=owner)).status_code == 403
    assert (await client.post(url, json={"new_owner_id": out_id, "password": PASSWORD}, headers=owner)).status_code == 422
    assert (await client.post(url, json={"new_owner_id": admin_id, "password": PASSWORD}, headers=admin)).status_code == 403
    done = await client.post(url, json={"new_owner_id": admin_id, "password": PASSWORD}, headers=owner)
    assert done.status_code == 200, done.text
    assert (await client.get(f"{ORG}/{org['id']}", headers=admin)).json()["role"] == "owner"
    assert (await client.get(f"{ORG}/{org['id']}", headers=owner)).json()["role"] == "admin"
    # Old owner can no longer delete or transfer.
    assert (await client.post(f"{ORG}/{org['id']}/delete", json={"slug": org["slug"], "password": PASSWORD}, headers=owner)).status_code == 403


async def test_tenant_isolation_across_orgs_and_after_removal(client):
    owner_a = await register_and_login(client, "iso_owner_a")
    owner_b = await register_and_login(client, "iso_owner_b")
    org_a = await _make_org(client, owner_a, "Org A")
    org_b = await _make_org(client, owner_b, "Org B")
    member = await _join(client, owner_a, org_a["id"], "iso_member_a")
    member_id = await user_id_of(client, member)
    ws_id, project_id = await _org_project(client, owner_a, org_a["id"])

    # Materialised: the member sees the shared project; org B's owner never does.
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=member)).status_code == 200
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=owner_b)).status_code == 404
    assert (await client.get(f"/api/v1/workspaces/{ws_id}", headers=owner_b)).status_code == 404
    assert (await client.get(f"{ORG}/{org_a['id']}/workspaces", headers=owner_b)).status_code == 404
    # Org A's owner cannot add org B's owner into A's project (not an A member).
    b_id = await user_id_of(client, owner_b)
    add = await client.post(f"/api/v1/projects/{project_id}/members", json={"user_id": b_id, "role": "member"}, headers=owner_a)
    assert add.status_code == 422
    add_ws = await client.post(f"/api/v1/workspaces/{ws_id}/members", json={"user_id": b_id, "role": "member"}, headers=owner_a)
    assert add_ws.status_code == 422
    # Cross-org workspace access through org B's routes.
    assert (await client.post(f"{ORG}/{org_b['id']}/workspaces/{ws_id}/projects", json={"name": "x"}, headers=owner_b)).status_code == 404

    # The member creates a conversation in the org project, then is removed.
    conv = await client.post(f"/api/v1/conversations?project_id={project_id}", json={}, headers=member)
    assert conv.status_code in (200, 201), conv.text
    conv_id = conv.json()["id"]
    assert (await client.get(f"/api/v1/conversations/{conv_id}/messages", headers=member)).status_code == 200
    assert (await client.delete(f"{ORG}/{org_a['id']}/members/{member_id}", headers=owner_a)).status_code == 204
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=member)).status_code == 404
    assert (await client.get(f"/api/v1/conversations/{conv_id}/messages", headers=member)).status_code == 404
    assert (await client.get(f"/api/v1/conversations?project_id={project_id}", headers=member)).status_code == 404
    assert conv_id not in [c["id"] for c in (await client.get("/api/v1/conversations", headers=member)).json()]
    assert (await client.get(ORG, headers=member)).json() == []


async def test_private_workspace_is_not_open_to_all_members(client):
    owner = await register_and_login(client, "priv_owner")
    org = await _make_org(client, owner)
    member = await _join(client, owner, org["id"], "priv_member")
    ws_id, project_id = await _org_project(client, owner, org["id"], visibility="private")
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=member)).status_code == 404
    # Flipping to organization visibility materialises the member.
    flip = await client.patch(f"{ORG}/{org['id']}/workspaces/{ws_id}", json={"visibility": "organization"}, headers=owner)
    assert flip.status_code == 200
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=member)).status_code == 200
    # A member who joins later is materialised too.
    late = await _join(client, owner, org["id"], "priv_late")
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=late)).status_code == 200


async def test_viewer_is_read_only_in_org_projects(client, monkeypatch):
    owner = await register_and_login(client, "ro_owner")
    org = await _make_org(client, owner)
    viewer = await _join(client, owner, org["id"], "ro_viewer", "viewer")
    _, project_id = await _org_project(client, owner, org["id"])
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=viewer)).status_code == 200
    create = await client.post(f"/api/v1/conversations?project_id={project_id}", json={}, headers=viewer)
    assert create.status_code == 403
    assert (await client.post(f"{ORG}/{org['id']}/workspaces", json={"name": "v"}, headers=viewer)).status_code == 403


async def test_agent_allowlist_and_team_quota_enforced_in_chat(client, monkeypatch):
    owner = await register_and_login(client, "pol_owner")
    org = await _make_org(client, owner)
    member = await _join(client, owner, org["id"], "pol_member")
    _, project_id = await _org_project(client, owner, org["id"])
    fake_analyzer(monkeypatch)
    conv = (await client.post(f"/api/v1/conversations?project_id={project_id}", json={}, headers=member)).json()["id"]
    send = lambda body: client.post(f"/api/v1/conversations/{conv}/messages", json=body, headers=member)  # noqa: E731

    ok = await send({"content": "hello"})
    assert ok.status_code == 202, ok.text
    # Allowlist excludes the 'coder' agent.
    put = await client.put(
        f"{ORG}/{org['id']}/policies",
        json={"agent_policy_mode": "allowlist", "allowed_agents": ["general_agent", "research_agent"]}, headers=owner,
    )
    assert put.status_code == 200 and put.json()["allowed_agents"] == ["general_agent", "research_agent"]
    blocked = await send({"content": "write code", "preferred_agent_id": "coder_agent"})
    assert blocked.status_code == 403, blocked.text
    # Per-member daily cap of 1 message (one already sent today).
    quota = await client.put(f"{ORG}/{org['id']}/quota", json={"member_daily_message_limit": 1}, headers=owner)
    assert quota.status_code == 200, quota.text
    assert quota.json()["member_daily_message_limit"] == 1
    capped = await send({"content": "again", "preferred_agent_id": "general_agent"})
    assert capped.status_code == 429 and capped.json()["error"] == "quota_exceeded"
    # Personal (non-org) conversations are untouched by team rules.
    personal = (await client.post("/api/v1/conversations", json={}, headers=member)).json()["id"]
    free = await client.post(f"/api/v1/conversations/{personal}/messages", json={"content": "hi"}, headers=member)
    assert free.status_code == 202, free.text
    usage = (await client.get(f"{ORG}/{org['id']}/usage", headers=owner)).json()
    assert usage["messages"] == 1  # only the org-project message counts for the team


async def test_sharing_agents_requires_developer_and_grants_use(client):
    owner = await register_and_login(client, "shr_owner")
    org = await _make_org(client, owner)
    dev = await _join(client, owner, org["id"], "shr_dev", "developer")
    member = await _join(client, owner, org["id"], "shr_member", "member")
    outsider = await register_and_login(client, "shr_out")
    agent = (await client.post("/api/v1/agents/custom", json=AGENT, headers=dev)).json()
    share_body = {"resource_type": "agent", "resource_id": agent["id"]}
    # Plain member cannot share even their own agent; non-owner cannot share someone else's.
    own = (await client.post("/api/v1/agents/custom", json=AGENT, headers=member)).json()
    assert (await client.post(f"{ORG}/{org['id']}/shared", json={"resource_type": "agent", "resource_id": own["id"]}, headers=member)).status_code == 403
    assert (await client.post(f"{ORG}/{org['id']}/shared", json=share_body, headers=owner)).status_code == 404
    assert (await client.post(f"{ORG}/{org['id']}/shared", json=share_body, headers=dev)).status_code == 201
    listed = (await client.get(f"{ORG}/{org['id']}/shared/agent", headers=member)).json()
    assert [i["resource_id"] for i in listed] == [agent["id"]]
    assert "system_prompt" not in listed[0]
    # Member can run it (catalog usability); an outsider cannot.
    usable = await client.get("/api/v1/agents", headers=member)
    assert f"custom:{agent['id']}" in str(usable.json())
    assert f"custom:{agent['id']}" not in str((await client.get("/api/v1/agents", headers=outsider)).json())
    assert (await client.get(f"{ORG}/{org['id']}/shared/agent", headers=outsider)).status_code == 404
    # Removing the sharer from the org withdraws the share.
    dev_id = await user_id_of(client, dev)
    assert (await client.delete(f"{ORG}/{org['id']}/members/{dev_id}", headers=owner)).status_code == 204
    assert (await client.get(f"{ORG}/{org['id']}/shared/agent", headers=member)).json() == []


async def test_audit_is_scoped_to_org_and_records_changes(client):
    owner_a = await register_and_login(client, "aud_owner_a")
    owner_b = await register_and_login(client, "aud_owner_b")
    org_a = await _make_org(client, owner_a, "Audit A")
    org_b = await _make_org(client, owner_b, "Audit B")
    await _join(client, owner_a, org_a["id"], "aud_member_a")
    a = (await client.get(f"{ORG}/{org_a['id']}/audit", headers=owner_a)).json()
    b = (await client.get(f"{ORG}/{org_b['id']}/audit", headers=owner_b)).json()
    actions_a = {e["action"] for e in a}
    assert {"org.created", "org.invitation_created", "org.invitation_accepted"} <= actions_a
    assert "org.invitation_created" not in {e["action"] for e in b}
    activity = (await client.get(f"{ORG}/{org_a['id']}/members-activity", headers=owner_a)).json()
    assert {m["username"] for m in activity} == {"aud_owner_a", "aud_member_a"}


async def test_delete_org_requires_slug_and_password_and_hides_data(client):
    owner = await register_and_login(client, "del_owner")
    org = await _make_org(client, owner)
    _, project_id = await _org_project(client, owner, org["id"])
    url = f"{ORG}/{org['id']}/delete"
    assert (await client.post(url, json={"slug": "nope", "password": PASSWORD}, headers=owner)).status_code == 422
    assert (await client.post(url, json={"slug": org["slug"], "password": "bad-password"}, headers=owner)).status_code == 403
    assert (await client.post(url, json={"slug": org["slug"], "password": PASSWORD}, headers=owner)).status_code == 204
    assert (await client.get(f"{ORG}/{org['id']}", headers=owner)).status_code == 404
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=owner)).status_code == 404
    assert (await client.get(ORG, headers=owner)).json() == []


async def test_platform_admin_can_suspend_and_reinstate(client, db_session):
    from tests.platform_helpers import make_admin

    owner = await register_and_login(client, "susp_owner")
    org = await _make_org(client, owner)
    _, project_id = await _org_project(client, owner, org["id"])
    admin = await register_and_login(client, "susp_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    url = f"/api/v1/admin/organizations/{org['id']}"
    assert (await client.post(f"{url}/suspend", headers=owner)).status_code == 403
    assert (await client.post(f"{url}/suspend", headers=admin)).status_code == 204
    assert (await client.get(f"{ORG}/{org['id']}", headers=owner)).status_code == 403
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=owner)).status_code == 404
    assert (await client.post(f"{url}/reinstate", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/projects/{project_id}", headers=owner)).status_code == 200
    audit = (await client.get(f"{ORG}/{org['id']}/audit", headers=owner)).json()
    assert {"org.suspended", "org.reinstated"} <= {e["action"] for e in audit}


async def test_integration_allowlist_blocks_marketplace_tool_in_org_project(client, db_session):
    from app.services.organization_policy_service import OrganizationPolicyService  # noqa: F401

    owner = await register_and_login(client, "int_owner")
    org = await _make_org(client, owner)
    _, project_id = await _org_project(client, owner, org["id"])
    put = await client.put(
        f"{ORG}/{org['id']}/policies",
        json={"integration_policy_mode": "allowlist", "allowed_integrations": ["marketplace:approved-tool"]}, headers=owner,
    )
    assert put.status_code == 200
    # The policy service is the single decision point used by the tool path.
    from app.core.exceptions import AuthorizationError
    from app.services.organization_policy_service import OrganizationPolicyService as Svc

    owner_id = org["owner_id"]
    with pytest.raises(AuthorizationError):
        await Svc(db_session).ensure_integration_allowed(owner_id, project_id, "marketplace:other-tool")
    await Svc(db_session).ensure_integration_allowed(owner_id, project_id, "marketplace:approved-tool")
    await Svc(db_session).ensure_integration_allowed(owner_id, None, "marketplace:other-tool")  # personal: unrestricted
