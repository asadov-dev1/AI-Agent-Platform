"""Helpers shared by the platform-feature tests (RBAC, files, memory,
agents, workflows, evaluations, ...)."""
import json

from sqlalchemy import update

from app.domain.users.models import User

PASSWORD = "correct-horse-battery"


async def register_and_login(client, username: str) -> dict:
    """Registers ``username`` and returns its Authorization headers."""
    response = await client.post(
        "/api/v1/auth/register", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 201, response.text
    login = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def user_id_of(client, headers: dict) -> int:
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return me.json()["id"]


async def make_admin(session, user_id: int) -> None:
    await session.execute(update(User).where(User.id == user_id).values(role="admin"))
    await session.commit()


async def create_project(client, headers: dict, name: str = "proj") -> int:
    workspace = await client.post("/api/v1/workspaces", json={"name": f"ws-{name}"}, headers=headers)
    assert workspace.status_code == 201, workspace.text
    project = await client.post(
        f"/api/v1/projects?workspace_id={workspace.json()['id']}",
        json={"name": name},
        headers=headers,
    )
    assert project.status_code == 201, project.text
    return project.json()["id"]


def fake_analyzer(monkeypatch, complexity: str = "low", category: str = "general"):
    """Scripts the Task Analyzer's provider call made by the chat route."""
    from app.services import chat_factory as chat_route
    from app.clients.llm.base import LLMUsage

    calls = {"count": 0}

    class FakeAnalyzerLLMClient:
        def __init__(self, *args, **kwargs):
            pass

        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            calls["count"] += 1
            return (
                json.dumps(
                    {
                        "task_category": category,
                        "complexity": complexity,
                        "required_agents": [],
                        "required_tools": [],
                        "estimated_risk_level": "low",
                        "suggested_execution_steps": ["answer"],
                    }
                ),
                LLMUsage(),
            )

    monkeypatch.setattr(chat_route, "OpenRouterClient", FakeAnalyzerLLMClient)
    return calls
