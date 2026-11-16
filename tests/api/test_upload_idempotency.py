import pytest
from sqlalchemy import text

from tests.platform_helpers import create_project, register_and_login

pytestmark = pytest.mark.asyncio

KEY = "upload-key-0123456789abcdef"


async def _up(client, h, project, data=b"hello world", key=KEY, name="a.txt"):
    return await client.post(
        f"/api/v1/projects/{project}/files", files={"file": (name, data, "text/plain")},
        headers={**h, **({"Idempotency-Key": key} if key else {})},
    )


async def test_retry_with_same_key_returns_same_file(client, db_session):
    h = await register_and_login(client, "idem_a")
    project = await create_project(client, h)
    first, second = await _up(client, h, project), await _up(client, h, project)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    n = (await db_session.execute(text("SELECT count(*) FROM project_files"))).scalar()
    assert n == 1


async def test_same_key_different_content_is_a_conflict(client):
    h = await register_and_login(client, "idem_b")
    project = await create_project(client, h)
    await _up(client, h, project)
    assert (await _up(client, h, project, data=b"other bytes")).status_code == 409


async def test_without_key_uploads_are_independent_and_key_is_per_user(client):
    a = await register_and_login(client, "idem_c")
    b = await register_and_login(client, "idem_d")
    pa, pb = await create_project(client, a, "pa"), await create_project(client, b, "pb")
    one = await _up(client, a, pa, key=None)
    two = await _up(client, a, pa, key=None)
    assert one.json()["id"] != two.json()["id"]
    assert (await _up(client, a, pa)).json()["id"] != (await _up(client, b, pb)).json()["id"]


async def test_malformed_key_rejected(client):
    h = await register_and_login(client, "idem_e")
    project = await create_project(client, h)
    assert (await _up(client, h, project, key="short")).status_code == 422
