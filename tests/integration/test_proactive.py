"""Proactive intelligence through the real API, service and database.
Outbound fetches are replaced at the ``_observe`` seam; everything else
(change detection, gating, history, ownership, goals) is real."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.database.session import new_worker_session_context
from app.domain.notifications.models import Notification
from app.domain.proactive.models import HeldNotification, Monitor
from app.services import proactive_service as ps
from tests.platform_helpers import register_and_login, user_id_of


def _observe_returning(monkeypatch, texts):
    it = iter(texts)

    async def fake(self, m):
        value = next(it)
        if isinstance(value, Exception):
            raise value
        return value, {}

    monkeypatch.setattr(ps.ProactiveService, "_observe", fake)


async def _check(monitor_id):
    result = await ps.run_monitor(monitor_id)
    return result


@pytest.mark.asyncio
async def test_monitor_lifecycle_change_detection_and_isolation(independent_session_client, monkeypatch):
    client = independent_session_client
    h = await register_and_login(client, "pro1")
    other = await register_and_login(client, "pro2")
    uid = await user_id_of(client, h)
    r = await client.post("/api/v1/proactive/monitors", headers=h, json={
        "name": "Pricing", "kind": "web", "target": "https://example.com/pricing",
        "interval_minutes": 5, "config": {"min_change_ratio": 0.05, "failure_threshold": 2}})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    assert (await client.get(f"/api/v1/proactive/monitors/{mid}", headers=other)).status_code == 404

    _observe_returning(monkeypatch, [
        "Plan A costs 10 dollars " * 5,                       # baseline
        "Plan A costs 10 dollars " * 5,                       # unchanged
        "Totally redesigned page with new plans " * 5,        # meaningful
        ps.ToolExecutionError("boom"), ps.ToolExecutionError("boom"),  # 2 failures -> critical
    ])
    assert await _check(mid) == "ok"
    assert await _check(mid) == "ok"
    assert await _check(mid) == "triggered"
    assert await _check(mid) == "failed"
    assert await _check(mid) == "failed"

    checks = (await client.get(f"/api/v1/proactive/monitors/{mid}/checks", headers=h)).json()
    assert [c["triggered"] for c in checks] == [True, False, True, False, False]
    notes = (await client.get("/api/v1/notifications", headers=h)).json()
    assert len(notes) == 2 and any("Critical" in n["title"] for n in notes)
    assert (await client.get("/api/v1/notifications", headers=other)).json() == []

    # pause / resume / cancel
    assert (await client.post(f"/api/v1/proactive/monitors/{mid}/pause", headers=h)).json()["status"] == "paused"
    assert await _check(mid) == "skipped"  # paused monitors never run
    assert (await client.post(f"/api/v1/proactive/monitors/{mid}/resume", headers=h)).json()["status"] == "active"
    assert (await client.post(f"/api/v1/proactive/monitors/{mid}/cancel", headers=h)).json()["status"] == "cancelled"
    assert (await client.get(f"/api/v1/proactive/monitors/{mid}", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_quiet_hours_hold_then_release(independent_session_client, monkeypatch):
    client = independent_session_client
    h = await register_and_login(client, "pro3")
    uid = await user_id_of(client, h)
    now = datetime.now(timezone.utc)
    start = (now.hour * 60 + now.minute - 1) % 1440
    end = (start + 120) % 1440
    r = await client.put("/api/v1/proactive/notification-preferences", headers=h, json={
        "quiet_enabled": True, "quiet_start_minute": start, "quiet_end_minute": end, "timezone": "UTC"})
    assert r.status_code == 200, r.text
    mid = (await client.post("/api/v1/proactive/monitors", headers=h, json={
        "name": "Q", "kind": "api", "target": "https://example.com/api",
        "config": {"min_change_ratio": 0.01}})).json()["id"]
    _observe_returning(monkeypatch, ["a" * 200, "b" * 200])
    await _check(mid)
    await _check(mid)
    assert (await client.get("/api/v1/notifications", headers=h)).json() == []
    async with new_worker_session_context() as s:
        held = (await s.execute(select(HeldNotification).where(HeldNotification.user_id == uid))).scalars().all()
        assert len(held) == 1
        held[0].release_at = now - timedelta(minutes=1)
        # quiet hours end -> disable and release
        await s.commit()
    await client.put("/api/v1/proactive/notification-preferences", headers=h, json={"quiet_enabled": False})
    assert await ps.release_held_notifications() == 1
    assert len((await client.get("/api/v1/notifications", headers=h)).json()) == 1


@pytest.mark.asyncio
async def test_goals_progress_priorities_and_recurring_run(independent_session_client):
    client = independent_session_client
    h = await register_and_login(client, "pro4")
    other = await register_and_login(client, "pro5")
    soon = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    g1 = (await client.post("/api/v1/proactive/goals", headers=h, json={
        "title": "Ship launch plan", "importance": 4, "deadline_at": soon,
        "milestones": [{"title": "draft"}, {"title": "review"}]})).json()
    g2 = (await client.post("/api/v1/proactive/goals", headers=h, json={
        "title": "Weekly market scan", "importance": 2,
        "run_prompt": "Summarize this week's competitor news", "interval_minutes": 15})).json()
    ranked = (await client.get("/api/v1/proactive/priorities", headers=h)).json()
    assert ranked[0]["goal"]["id"] == g1["id"] and "due within 24h" in ranked[0]["reasons"]
    assert (await client.get(f"/api/v1/proactive/goals/{g1['id']}", headers=other)).status_code == 404

    done = (await client.patch(f"/api/v1/proactive/goals/{g1['id']}", headers=h, json={
        "milestones": [{"title": "draft", "done": True}, {"title": "review", "done": True}]})).json()
    assert done["progress"] == 100 and done["status"] == "completed"

    # force the recurring goal due: a goal run is queued with plan approval, then pause stops it
    async with new_worker_session_context() as s:
        from app.domain.proactive.models import ProactiveGoal
        g = await s.get(ProactiveGoal, g2["id"])
        g.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await s.commit()
    assert await ps.dispatch_due_goals() == 1
    got = (await client.get(f"/api/v1/proactive/goals/{g2['id']}", headers=h)).json()
    assert got["run_count"] == 1 and got["last_run_id"]
    events = (await client.get(f"/api/v1/proactive/goals/{g2['id']}/events", headers=h)).json()
    assert "run_started" in [e["kind"] for e in events]
    assert (await client.post(f"/api/v1/proactive/goals/{g2['id']}/pause", headers=h)).json()["next_run_at"] is None
