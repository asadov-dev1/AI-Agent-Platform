"""Agents read knowledge shared into the user's organization -- only while
the user is a live member, only the shared entity itself, never others'."""
from contextlib import asynccontextmanager

import pytest

from app.tools import memory_tools
from app.tools.base import ToolContext
from tests.api.test_organizations import _join, _make_org
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
ORG = "/api/v1/organizations"


@pytest.fixture
def worker_sessions(monkeypatch, db_session):
    # The test client shares one session; the tool must see its rows.
    @asynccontextmanager
    async def ctx():
        yield db_session

    monkeypatch.setattr(memory_tools, "new_worker_session_context", ctx)


async def _ask(user_id: int, entity: str) -> str:
    return await memory_tools.KnowledgeQueryTool().execute({"entity": entity}, ToolContext(user_id=user_id))


async def test_shared_knowledge_reaches_members_only(client, worker_sessions):
    owner = await register_and_login(client, "sk_owner")
    org = await _make_org(client, owner)
    member = await _join(client, owner, org["id"], "sk_member", "member")
    outsider = await register_and_login(client, "sk_outsider")
    member_id, outsider_id = await user_id_of(client, member), await user_id_of(client, outsider)

    made = await client.post(
        "/api/v1/knowledge/entities",
        json={"name": "Release Policy", "type": "concept", "description": "Ship on Tuesdays"},
        headers=owner,
    )
    assert made.status_code == 201, made.text
    private = await client.post(
        "/api/v1/knowledge/entities",
        json={"name": "Owner Secret", "type": "concept", "description": "not shared"},
        headers=owner,
    )
    assert private.status_code == 201

    # Not shared yet: nobody else sees it.
    assert "No such entity" in await _ask(member_id, "release policy")

    shared = await client.post(
        f"{ORG}/{org['id']}/shared", json={"resource_type": "knowledge", "resource_id": made.json()["id"]},
        headers=owner,
    )
    assert shared.status_code == 201, shared.text

    answer = await _ask(member_id, "Release Policy")
    assert "Ship on Tuesdays" in answer and "Shared by a member" in answer
    assert "No such entity" in await _ask(outsider_id, "Release Policy")
    assert "No such entity" in await _ask(member_id, "Owner Secret")

    # Membership removal cuts access immediately.
    assert (await client.delete(f"{ORG}/{org['id']}/members/{member_id}", headers=owner)).status_code == 204
    assert "No such entity" in await _ask(member_id, "Release Policy")
