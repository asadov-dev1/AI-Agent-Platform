from app.services.notification_service import NotificationService
from tests.platform_helpers import register_and_login, user_id_of


async def test_notifications_are_private_listed_and_markable(client, db_session):
    a = await register_and_login(client, "note_a")
    b = await register_and_login(client, "note_b")
    aid = await user_id_of(client, a)
    svc = NotificationService(db_session)
    first = await svc.notify(aid, kind="x", title="one", body="password=hunter2 failed")
    first_id = first.id
    await svc.notify(aid, kind="x", title="two")
    await db_session.commit()

    listed = (await client.get("/api/v1/notifications", headers=a)).json()
    assert [n["title"] for n in listed] == ["two", "one"]
    assert "hunter2" not in listed[1]["body"]
    assert (await client.get("/api/v1/notifications", headers=b)).json() == []
    assert (await client.get("/api/v1/notifications/unread-count", headers=a)).json() == {"unread": 2}

    assert (await client.post(f"/api/v1/notifications/{first_id}/read", headers=b)).status_code == 404
    marked = await client.post(f"/api/v1/notifications/{first_id}/read", headers=a)
    assert marked.json() == {"unread": 1}
    assert (await client.post(f"/api/v1/notifications/{first_id}/read", headers=a)).status_code == 200
    assert len((await client.get("/api/v1/notifications?unread_only=true", headers=a)).json()) == 1
    assert (await client.post("/api/v1/notifications/read-all", headers=a)).json() == {"unread": 0}
    assert (await client.post("/api/v1/notifications/999999/read", headers=a)).status_code == 404


async def test_stream_validates_cursor_and_requires_auth(client):
    a = await register_and_login(client, "note_stream")
    assert (await client.get("/api/v1/notifications/stream")).status_code in (401, 403)
    assert (
        await client.get("/api/v1/notifications/stream", headers={**a, "Last-Event-ID": "abc"})
    ).status_code == 422
    assert (await client.get("/api/v1/notifications/stream?after_id=-1", headers=a)).status_code == 422
