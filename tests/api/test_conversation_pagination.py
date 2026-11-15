import pytest

from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio

LIST_URL = "/api/v1/conversations"
INT32_MAX = 2_147_483_647


async def _register_and_login(client, username: str) -> dict:
    await client.post(
        "/api/v1/auth/register", json={"username": username, "password": "hunter22222"}
    )
    login = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": "hunter22222"}
    )
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _seed_for(db_session, username: str, count: int) -> list[int]:
    user = await UserRepository(db_session).get_by_username(username)
    repo = ConversationRepository(db_session)
    ids = [(await repo.create(user.id, title=f"c{i}")).id for i in range(count)]
    await db_session.commit()
    return ids


async def test_listing_without_params_returns_at_most_the_default_page_size(client, db_session):
    headers = await _register_and_login(client, "pg_default")
    ids = await _seed_for(db_session, "pg_default", 55)

    resp = await client.get(LIST_URL, headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 50  # default limit, not all 55
    assert [c["id"] for c in body] == list(reversed(ids))[:50]


async def test_cursor_walk_through_the_api_returns_everything_exactly_once(client, db_session):
    headers = await _register_and_login(client, "pg_walk")
    ids = await _seed_for(db_session, "pg_walk", 11)

    seen, before_id, pages = [], None, 0
    while True:
        params = {"limit": 4}
        if before_id is not None:
            params["before_id"] = before_id
        resp = await client.get(LIST_URL, params=params, headers=headers)
        assert resp.status_code == 200
        page = resp.json()
        if not page:
            break
        assert len(page) <= 4
        seen.extend(c["id"] for c in page)
        before_id = page[-1]["id"]
        pages += 1

    assert seen == list(reversed(ids))
    assert pages == 3  # 4 + 4 + 3


async def test_pages_never_leak_another_users_conversations(client, db_session):
    alice = await _register_and_login(client, "pg_alice")
    await _register_and_login(client, "pg_bob")
    alice_ids = await _seed_for(db_session, "pg_alice", 3)
    bob_ids = await _seed_for(db_session, "pg_bob", 3)

    # Even a cursor above every id (Bob's included) only yields Alice's rows.
    resp = await client.get(LIST_URL, params={"before_id": INT32_MAX}, headers=alice)

    returned = {c["id"] for c in resp.json()}
    assert returned == set(alice_ids)
    assert not returned & set(bob_ids)


async def test_response_contract_is_still_a_bare_list_of_id_title_created_at(client, db_session):
    headers = await _register_and_login(client, "pg_shape")
    await _seed_for(db_session, "pg_shape", 1)

    body = (await client.get(LIST_URL, headers=headers)).json()

    assert isinstance(body, list)
    assert set(body[0]) == {"id", "title", "project_id", "created_at"}


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": -5},
        {"limit": "abc"},
        {"before_id": 0},
        {"before_id": -1},
        {"before_id": "abc"},
        {"before_id": INT32_MAX + 1},  # would overflow the INTEGER column -> 500 if unchecked
    ],
)
async def test_invalid_pagination_params_are_rejected_with_422_not_500(client, params):
    headers = await _register_and_login(client, "pg_invalid")

    resp = await client.get(LIST_URL, params=params, headers=headers)

    assert resp.status_code == 422


async def test_max_limit_and_max_cursor_are_accepted(client):
    headers = await _register_and_login(client, "pg_bounds")

    resp = await client.get(LIST_URL, params={"limit": 100, "before_id": INT32_MAX}, headers=headers)

    assert resp.status_code == 200
    assert resp.json() == []


async def test_title_longer_than_the_column_is_rejected_with_422_not_a_database_500(client):
    headers = await _register_and_login(client, "pg_title_long")

    resp = await client.post(LIST_URL, json={"title": "t" * 256}, headers=headers)

    assert resp.status_code == 422


async def test_title_at_exactly_the_column_width_is_accepted(client):
    headers = await _register_and_login(client, "pg_title_ok")

    resp = await client.post(LIST_URL, json={"title": "t" * 255}, headers=headers)

    assert resp.status_code == 201
    assert len(resp.json()["title"]) == 255


async def test_listing_still_requires_authentication(client):
    resp = await client.get(LIST_URL, params={"limit": 5})

    assert resp.status_code in (401, 403)
