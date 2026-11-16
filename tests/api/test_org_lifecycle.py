"""Phase 13 closure: session revocation cuts access tokens at once, membership
removal ends access to org-shared goals/knowledge, and deleted organizations
are purged in a resumable, retention-respecting, audit-preserving way."""
import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import decode_access_token
from app.database.session import get_session_factory
from app.domain.audit.models import AuditLog
from app.domain.files.models import ProjectFile
from app.domain.organizations.models import Organization, OrganizationMember, OrganizationShare
from app.domain.workspaces.models import Workspace
from app.services.file_storage import FileStorageError
from app.services.organization_purge_service import OrganizationPurgeService, run_due_purges
from tests.api.test_organizations import _join, _make_org, _org_project
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import PASSWORD, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")

ORG = "/api/v1/organizations"


async def _login_headers(client, username):
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_revoked_session_invalidates_its_access_token_immediately(client):
    first = await register_and_login(client, "rev_user")
    second = await _login_headers(client, "rev_user")
    assert (await client.get("/api/v1/auth/me", headers=first)).status_code == 200
    sessions = (await client.get("/api/v1/auth/sessions", headers=second)).json()
    assert len(sessions) == 2
    # Revoke the session that issued ``first`` (the older one) from the other session.
    older = decode_access_token(first["Authorization"].split()[1], get_settings()).session_id
    assert older in {s["session_id"] for s in sessions}
    assert (await client.delete(f"/api/v1/auth/sessions/{older}", headers=second)).status_code == 204
    revoked = await client.get("/api/v1/auth/me", headers=first)
    assert revoked.status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=second)).status_code == 200  # untouched
    # Sign out everywhere ends the remaining token too.
    assert (await client.delete("/api/v1/auth/sessions", headers=second)).status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=second)).status_code == 401


async def test_membership_removal_ends_shared_goal_and_knowledge_access(client):
    owner = await register_and_login(client, "ms_owner")
    org = await _make_org(client, owner)
    leaver = await _join(client, owner, org["id"], "ms_leaver", "member")
    stayer = await _join(client, owner, org["id"], "ms_stayer", "member")
    leaver_id = await user_id_of(client, leaver)

    async def share(headers, kind):
        if kind == "goal":
            made = await client.post("/api/v1/proactive/goals", json={"title": f"goal of {kind}"}, headers=headers)
        else:
            made = await client.post("/api/v1/knowledge/entities", json={"name": "Team fact", "type": "concept", "description": "x"}, headers=headers)
        assert made.status_code == 201, made.text
        shared = await client.post(f"{ORG}/{org['id']}/shared", json={"resource_type": kind, "resource_id": made.json()["id"]}, headers=headers)
        assert shared.status_code == 201, shared.text
        return made.json()["id"]

    await share(leaver, "goal")
    await share(leaver, "knowledge")
    stayer_goal = await share(stayer, "goal")
    assert len((await client.get(f"{ORG}/{org['id']}/shared/goal", headers=stayer)).json()) == 2
    assert len((await client.get(f"{ORG}/{org['id']}/shared/knowledge", headers=leaver)).json()) == 1

    assert (await client.delete(f"{ORG}/{org['id']}/members/{leaver_id}", headers=owner)).status_code == 204

    # Immediately: no read access, and the leaver's own shares disappear for everyone.
    for kind in ("goal", "knowledge"):
        assert (await client.get(f"{ORG}/{org['id']}/shared/{kind}", headers=leaver)).status_code == 404
    remaining = (await client.get(f"{ORG}/{org['id']}/shared/goal", headers=stayer)).json()
    assert [r["resource_id"] for r in remaining] == [stayer_goal]  # other members' data preserved
    assert (await client.get(f"{ORG}/{org['id']}/shared/knowledge", headers=stayer)).json() == []
    # The leaver still owns (and can read) their own goal -- only the share ended.
    assert len((await client.get("/api/v1/proactive/goals", headers=leaver)).json()) == 1


class _FakeStorage:
    def __init__(self, fail_first=False):
        self.deleted, self._fail = [], fail_first

    async def delete(self, key):
        if self._fail:
            self._fail = False
            raise FileStorageError("boom")
        self.deleted.append(key)


async def test_deleted_org_purge_is_retained_resumable_and_keeps_audit_and_member_data(independent_session_client):
    client = independent_session_client
    owner = await register_and_login(client, "pg_owner")
    member = await _join(client, owner, (org := await _make_org(client, owner))["id"], "pg_member", "member")
    owner_id = org["owner_id"]
    ws_id, project_id = await _org_project(client, owner, org["id"])
    personal = await client.post("/api/v1/workspaces", json={"name": "personal"}, headers=member)
    assert personal.status_code == 201
    goal = (await client.post("/api/v1/proactive/goals", json={"title": "member goal"}, headers=member)).json()
    assert (await client.post(f"{ORG}/{org['id']}/shared", json={"resource_type": "goal", "resource_id": goal["id"]}, headers=member)).status_code == 201

    factory = get_session_factory()
    async with factory() as session:
        for n in range(3):
            session.add(ProjectFile(
                project_id=project_id, user_id=owner_id, filename=f"f{n}.txt", content_type="text/plain",
                size_bytes=1, sha256="0" * 64, storage_key=f"k-{n}", status="ready",
            ))
        await session.commit()

    # Not deleted -> never purged.
    assert await OrganizationPurgeService(_FakeStorage()).purge(org["id"]) is False

    url = f"{ORG}/{org['id']}/delete"
    assert (await client.post(url, json={"slug": org["slug"], "password": PASSWORD}, headers=owner)).status_code == 204
    # Shares end at deletion; the member's goal itself stays theirs.
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OrganizationShare)) == 0

    # Retention window not elapsed -> sweep does nothing.
    assert await run_due_purges(30) == 0
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Workspace).where(Workspace.organization_id == org["id"])) == 1

    # First attempt: a blob delete fails (logged, tolerated); then a crash-like re-run resumes.
    storage = _FakeStorage(fail_first=True)
    assert await OrganizationPurgeService(storage).purge(org["id"]) is True
    assert await OrganizationPurgeService(storage).purge(org["id"]) is True  # idempotent
    assert sorted(storage.deleted) == ["k-1", "k-2"]  # k-0's blob failed -> orphan logged, row gone

    async with factory() as session:
        row = await session.get(Organization, org["id"])
        assert row.status == "deleted" and row.purged_at is not None  # tombstone kept for audit FKs
        assert await session.scalar(select(func.count()).select_from(ProjectFile)) == 0
        assert await session.scalar(select(func.count()).select_from(Workspace).where(Workspace.organization_id == org["id"])) == 0
        assert await session.scalar(select(func.count()).select_from(OrganizationMember).where(OrganizationMember.organization_id == org["id"])) == 0
        actions = set((await session.execute(select(AuditLog.action).where(AuditLog.organization_id == org["id"]))).scalars())
        assert {"org.deleted", "org.purged"} <= actions  # audit trail survives
    # The member's personal data is untouched.
    assert (await client.get(f"/api/v1/workspaces/{personal.json()['id']}", headers=member)).status_code == 200
    assert (await client.get(f"/api/v1/proactive/goals/{goal['id']}", headers=member)).status_code == 200


async def test_sweep_purges_only_after_retention(independent_session_client):
    client = independent_session_client
    owner = await register_and_login(client, "sw_owner")
    org = await _make_org(client, owner)
    await _org_project(client, owner, org["id"])
    assert (await client.post(f"{ORG}/{org['id']}/delete", json={"slug": org["slug"], "password": PASSWORD}, headers=owner)).status_code == 204
    assert await run_due_purges(30) == 0
    assert await run_due_purges(0) == 1
    assert await run_due_purges(0) == 0  # already purged
