import io
import json

import httpx
import pytest

from aiagent_platform import cli, config
from aiagent_platform.client import Client
from aiagent_platform.mcp_server import Server, serve


def _client(routes):
    def handler(request):
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"error": "not_found", "message": f"no route {key}"})
        status, body = routes[key]
        return httpx.Response(status, json=body)

    return Client("aap_k", base_url="http://api.test", transport=httpx.MockTransport(handler))


ME = lambda scopes: {"user_id": 1, "username": "u", "key_id": 1, "key_prefix": "aap_x", "name": "n",
                     "scopes": scopes, "rate_limit_per_minute": 10, "expires_at": None}


def _rpc(client, *messages):
    out = io.StringIO()
    serve(client, io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_mcp_lists_only_tools_the_key_may_use():
    c = _client({("GET", "/api/v1/public/me"): (200, ME(["agents:read", "goals:read"]))})
    (reply,) = _rpc(c, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert sorted(t["name"] for t in reply["result"]["tools"]) == ["list_agents", "list_goals"]


def test_mcp_call_unscoped_tool_is_unknown_not_forwarded():
    calls = []
    c = _client({("GET", "/api/v1/public/me"): (200, ME(["agents:read"]))})
    orig = c.request
    c.request = lambda *a, **k: (calls.append(a), orig(*a, **k))[1]
    (reply,) = _rpc(c, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "cancel_execution", "arguments": {"execution_id": 1}}})
    assert reply["error"]["code"] == -32602
    assert all("cancel" not in a[1] for a in calls)


def test_mcp_tool_call_and_api_error_becomes_tool_error():
    c = _client({
        ("GET", "/api/v1/public/me"): (200, ME(["agents:read", "goals:read"])),
        ("GET", "/api/v1/agents"): (200, [{"agent_id": "general", "display_name": "General", "description": "d"}]),
        ("GET", "/api/v1/proactive/goals"): (403, {"error": "authorization_error", "message": "denied by platform"}),
    })
    ok, bad = _rpc(c,
                   {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_agents", "arguments": {}}},
                   {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_goals", "arguments": {}}})
    assert ok["result"]["isError"] is False and "General" in ok["result"]["content"][0]["text"]
    assert bad["result"]["isError"] is True and "denied by platform" in bad["result"]["content"][0]["text"]


def test_mcp_argument_validation_and_protocol_basics():
    c = _client({("GET", "/api/v1/public/me"): (200, ME(["executions:read"]))})
    init, ping, bad_args, unknown, note = None, None, None, None, None
    replies = _rpc(
        c,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_execution", "arguments": {"execution_id": "x"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "nope"},
    )
    assert [r["id"] for r in replies] == [1, 2, 3, 4]  # the notification got no reply
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[2]["error"]["code"] == -32602 and replies[3]["error"]["code"] == -32601


def test_mcp_resources():
    c = _client({
        ("GET", "/api/v1/public/me"): (200, ME(["conversations:read"])),
        ("GET", "/api/v1/conversations"): (200, [{"id": 5, "title": "Hello", "project_id": None, "created_at": "x"}]),
        ("GET", "/api/v1/conversations/5/messages"): (200, [{"id": 1, "role": "user", "content": "hi", "status": "completed", "created_at": "x"}]),
    })
    listed, read, denied = _rpc(
        c,
        {"jsonrpc": "2.0", "id": 1, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "aiagent://conversations/5"}},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "aiagent://files/5"}},
    )
    uris = [r["uri"] for r in listed["result"]["resources"]]
    assert "aiagent://conversations/5" in uris and "aiagent://goals" not in uris
    assert "hi" in read["result"]["contents"][0]["text"]
    assert denied["error"]["code"] == -32002  # no files:read scope


def test_mcp_survives_garbage_input():
    c = _client({("GET", "/api/v1/public/me"): (200, ME([]))})
    out = io.StringIO()
    serve(c, io.StringIO("not json\n[1]\n"), out)
    assert [json.loads(l)["error"]["code"] for l in out.getvalue().splitlines()] == [-32700, -32700]


def test_config_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path / "cfg"))
    config.save({"api_key": "aap_secret", "base_url": "http://x"})
    assert oct(config.config_path().stat().st_mode & 0o777) == "0o600"
    assert oct(config.config_path().parent.stat().st_mode & 0o777) == "0o700"
    monkeypatch.delenv("AIAGENT_API_KEY", raising=False)
    assert config.resolve() == ("aap_secret", "http://x")
    monkeypatch.setenv("AIAGENT_API_KEY", "aap_env")
    assert config.resolve()[0] == "aap_env"
    assert config.clear() and not config.clear()


def test_cli_argument_rules_and_not_logged_in(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("AIAGENT_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["tasks", "get"])  # needs an id
    with pytest.raises(SystemExit) as e:
        cli.main(["agents"])
    assert "Not logged in" in str(e.value)


def test_cli_prints_table_and_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("AIAGENT_API_KEY", "aap_k")
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=[
        {"agent_id": "general", "display_name": "General", "description": "d", "capabilities": [], "source": "builtin"}]))
    monkeypatch.setattr(cli, "Client", lambda key, base_url: Client(key, base_url=base_url, transport=transport))
    assert cli.main(["agents"]) == 0
    assert "AGENT_ID" in capsys.readouterr().out
    assert cli.main(["--json", "agents"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["agent_id"] == "general"


def test_cli_error_exit_code(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("AIAGENT_API_KEY", "aap_k")
    transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"error": "authentication_error", "message": "Invalid key"}))
    monkeypatch.setattr(cli, "Client", lambda key, base_url: Client(key, base_url=base_url, transport=transport))
    assert cli.main(["whoami"]) == 1
    assert "Invalid key" in capsys.readouterr().err


RUN = {"id": 9, "workflow_id": None, "status": "queued", "goal": "ship it", "trigger": "goal", "created_at": "x"}


def test_mcp_run_goal_forwards_idempotency_key_and_is_scope_gated():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("Idempotency-Key")))
        if request.url.path == "/api/v1/public/me":
            return httpx.Response(200, json=ME(["workflows:read", "workflows:write"]))
        return httpx.Response(202, json=RUN)

    c = Client("aap_k", base_url="http://api.test", transport=httpx.MockTransport(handler))
    listed, called = _rpc(c, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                              "name": "run_goal", "arguments": {"goal": "ship it", "idempotency_key": "k" * 16}}})
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"run_goal", "cancel_workflow_run"} <= names
    assert called["result"]["isError"] is False
    assert ("POST", "/api/v1/workflow-runs/goal", "k" * 16) in seen

    read_only = _client({("GET", "/api/v1/public/me"): (200, ME(["workflows:read"]))})
    (reply,) = _rpc(read_only, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert "run_goal" not in {t["name"] for t in reply["result"]["tools"]}


def test_cli_run_goal_and_send_with_idempotency_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("AIAGENT_API_KEY", "aap_k")
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("Idempotency-Key")))
        return httpx.Response(202, json=RUN)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(cli, "Client", lambda key, base_url: Client(key, base_url=base_url, transport=transport))
    assert cli.main(["--json", "workflows", "run-goal", "--goal", "ship it", "--idempotency-key", "g" * 16]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == 9
    assert cli.main(["--json", "workflows", "run", "3", "--idempotency-key", "r" * 16]) == 0
    assert seen == [("POST", "/api/v1/workflow-runs/goal", "g" * 16), ("POST", "/api/v1/workflows/3/runs", "r" * 16)]
    with pytest.raises(SystemExit, match="needs --goal"):
        cli.main(["workflows", "run-goal"])
