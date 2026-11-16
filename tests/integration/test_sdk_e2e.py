"""The Python SDK, CLI and MCP server against the REAL application served
over HTTP (uvicorn on an ephemeral port, same event loop as the test)."""
import asyncio
import io
import json
import socket
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdks" / "python"))

from aiagent_platform import Client, PermissionDeniedError, AuthenticationError, cli  # noqa: E402
from aiagent_platform.management import ManagementClient  # noqa: E402
from aiagent_platform.mcp_server import serve  # noqa: E402
from app.main import app  # noqa: E402
from tests.conftest import _truncate_test_data  # noqa: E402

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def base_url():
    await _truncate_test_data()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task
    await _truncate_test_data()


def _register(url, name):
    httpx.post(f"{url}/api/v1/auth/register", json={"username": name, "password": "correct-horse-battery"}).raise_for_status()


async def test_sdk_cli_mcp_end_to_end(base_url, monkeypatch, tmp_path, capsys):
    def flow():
        _register(base_url, "sdk_user")
        with ManagementClient(base_url) as m:
            m.login("sdk_user", "correct-horse-battery")
            full = m.create_key("e2e", ["conversations:read", "conversations:write", "goals:read", "goals:write",
                                        "agents:read", "usage:read", "executions:read"])
            narrow = m.create_key("narrow", ["agents:read"])
            # keys cannot manage keys
            with Client(full["key"], base_url=base_url) as c:
                with pytest.raises(PermissionDeniedError):
                    c.request("GET", "/api/v1/developer/keys")

            with Client(full["key"], base_url=base_url) as c:
                me = c.me()
                assert me.username == "sdk_user" and "goals:write" in me.scopes
                conv = c.conversations.create("from sdk")
                assert [x.id for x in c.conversations.list()] == [conv.id]
                goal = c.goals.create("Ship the developer ecosystem", importance=4)
                assert c.goals.action(goal.id, "pause").status == "paused"
                assert [g.title for g in c.goals.list()] == ["Ship the developer ecosystem"]
                assert any(a.agent_id for a in c.agents.list())
                assert c.usage.quota() is not None
                assert c.executions.list() == []

            # scope enforcement through the SDK
            with Client(narrow["key"], base_url=base_url) as c:
                c.agents.list()
                with pytest.raises(PermissionDeniedError):
                    c.conversations.list()

            # MCP over the real API: narrow key sees one tool, full key sees more
            out = io.StringIO()
            serve(Client(narrow["key"], base_url=base_url),
                  io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"), out)
            assert [t["name"] for t in json.loads(out.getvalue())["result"]["tools"]] == ["list_agents"]
            out = io.StringIO()
            serve(Client(full["key"], base_url=base_url), io.StringIO(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "create_goal", "arguments": {"title": "Created via MCP"}}}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "resources/read",
                              "params": {"uri": "aiagent://goals"}}) + "\n"), out)
            created, listed = [json.loads(l) for l in out.getvalue().splitlines()]
            assert created["result"]["isError"] is False
            assert "Created via MCP" in listed["result"]["contents"][0]["text"]

            # CLI with the stored key
            monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path))
            monkeypatch.setenv("AIAGENT_API_KEY", full["key"])
            monkeypatch.setenv("AIAGENT_BASE_URL", base_url)
            assert cli.main(["--json", "whoami"]) == 0
            assert json.loads(capsys.readouterr().out)["username"] == "sdk_user"
            assert cli.main(["goals", "list"]) == 0
            assert "Ship the developer ecosystem" in capsys.readouterr().out

            # revocation is immediate
            m.revoke_key(full["id"])
            with Client(full["key"], base_url=base_url, max_retries=0) as c:
                with pytest.raises(AuthenticationError):
                    c.me()
            usage = m.key_usage(full["id"])["days"][-1]
            assert usage["requests"] >= 8 and usage["denied"] >= 1

    await asyncio.to_thread(flow)
