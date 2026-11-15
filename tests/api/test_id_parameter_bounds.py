"""Integer ids are PostgreSQL INTEGER columns. A well-formed but out-of-range
id (>= 2**31) used to pass request validation and make the database driver
raise on bind -- an HTTP 500 plus a stack trace in the logs for what is just
a bad client value. Every client-supplied id must be rejected with 422 at
the API boundary, and the legal maximum must still behave normally."""
import pytest

pytestmark = pytest.mark.asyncio

INT32_MAX = 2_147_483_647
TOO_BIG = INT32_MAX + 1


async def _auth(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _own_conversation_id(client, headers) -> int:
    return (await client.post("/api/v1/conversations", json={"title": "t"}, headers=headers)).json()["id"]


@pytest.mark.parametrize(
    "method, path_template, body",
    [
        ("GET", "/api/v1/conversations/{id}/messages", None),
        ("GET", "/api/v1/conversations/{id}/messages/stream", None),
        ("POST", "/api/v1/conversations/{id}/messages", {"content": "hello"}),
    ],
    ids=["list_messages", "stream_messages", "send_message"],
)
class TestConversationIdPathParameter:
    async def test_out_of_range_id_is_422_not_a_database_500(self, client, method, path_template, body):
        headers = await _auth(client, "idb_" + method.lower() + str(len(path_template)))

        resp = await client.request(method, path_template.format(id=TOO_BIG), json=body, headers=headers)

        assert resp.status_code == 422

    @pytest.mark.parametrize("bad_id", ["0", "-1", "abc"])
    async def test_non_positive_or_non_numeric_id_is_422(self, client, method, path_template, body, bad_id):
        headers = await _auth(client, "idb2_" + method.lower() + str(len(path_template)))

        resp = await client.request(method, path_template.format(id=bad_id), json=body, headers=headers)

        assert resp.status_code == 422

    async def test_the_largest_legal_id_is_a_normal_404_for_a_conversation_that_does_not_exist(
        self, client, method, path_template, body
    ):
        headers = await _auth(client, "idb3_" + method.lower() + str(len(path_template)))

        resp = await client.request(method, path_template.format(id=INT32_MAX), json=body, headers=headers)

        assert resp.status_code == 404


async def test_after_id_above_the_integer_range_is_422_not_a_database_500(client):
    headers = await _auth(client, "idb_after")
    conversation_id = await _own_conversation_id(client, headers)

    resp = await client.get(
        f"/api/v1/conversations/{conversation_id}/messages", params={"after_id": TOO_BIG}, headers=headers
    )

    assert resp.status_code == 422


async def test_after_id_zero_and_the_legal_maximum_are_accepted(client):
    headers = await _auth(client, "idb_after_ok")
    conversation_id = await _own_conversation_id(client, headers)
    url = f"/api/v1/conversations/{conversation_id}/messages"

    start = await client.get(url, params={"after_id": 0}, headers=headers)
    end = await client.get(url, params={"after_id": INT32_MAX}, headers=headers)

    assert start.status_code == 200 and end.status_code == 200
    assert end.json() == []
