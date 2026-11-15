import pytest

from app.core.config import get_settings
from app.core.security import create_access_token
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio


async def _register_and_login(client, username="alice", password="hunter22222"):
    await client.post("/api/v1/auth/register", json={"username": username, "password": password})
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    return resp.json()["access_token"]


async def test_cannot_read_another_users_conversation_messages(client, db_session):
    token_alice = await _register_and_login(client, "alice", "hunter22222")
    token_bob = await _register_and_login(client, "bob", "hunter22222")

    headers_alice = {"Authorization": f"Bearer {token_alice}"}
    headers_bob = {"Authorization": f"Bearer {token_bob}"}

    create_resp = await client.post(
        "/api/v1/conversations", json={"title": "alice private"}, headers=headers_alice
    )
    conversation_id = create_resp.json()["id"]

    # Bob tries to read Alice's conversation by guessing/incrementing the ID.
    idor_resp = await client.get(
        f"/api/v1/conversations/{conversation_id}/messages", headers=headers_bob
    )

    # Must be indistinguishable from "does not exist" -- not a 403 that
    # confirms the resource is real but owned by someone else.
    assert idor_resp.status_code == 404


async def test_cannot_send_message_into_another_users_conversation(client, db_session):
    token_alice = await _register_and_login(client, "alice", "hunter22222")
    token_bob = await _register_and_login(client, "bob", "hunter22222")

    headers_alice = {"Authorization": f"Bearer {token_alice}"}
    headers_bob = {"Authorization": f"Bearer {token_bob}"}

    create_resp = await client.post(
        "/api/v1/conversations", json={"title": "alice private"}, headers=headers_alice
    )
    conversation_id = create_resp.json()["id"]

    resp = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "hi"},
        headers=headers_bob,
    )
    assert resp.status_code == 404


async def test_request_without_token_is_rejected(client):
    resp = await client.get("/api/v1/conversations")
    assert resp.status_code in (401, 403)  # HTTPBearer raises 403 if header absent entirely


async def test_forged_token_with_wrong_secret_is_rejected(client):
    resp = await client.get(
        "/api/v1/conversations",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert resp.status_code == 401


async def test_inactive_user_token_is_rejected(client, db_session):
    token = await _register_and_login(client, "carol", "hunter22222")

    # Deactivate the user directly (simulating an admin action / ban).
    users = UserRepository(db_session)
    user = await users.get_by_username("carol")
    user.is_active = False
    await db_session.commit()

    resp = await client.get(
        "/api/v1/conversations", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


async def test_token_for_nonexistent_user_is_rejected(client):
    settings = get_settings()
    token = create_access_token(user_id=999999, settings=settings)
    resp = await client.get(
        "/api/v1/conversations", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401
