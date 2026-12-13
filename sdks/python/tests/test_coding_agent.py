"""aiagent code: local tools stay inside the project root, edits and
commands need approval, secrets need explicit consent, /undo works, and
the model loop round-trips tool calls through the platform API."""
import copy
from pathlib import Path

import pytest

from aiagent_platform.coding_agent import Approvals, CodingAgent, ToolError, Workspace


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.bodies = []

    def request(self, method, path, json_body=None, **_):
        assert (method, path) == ("POST", "/api/v1/agent-runtime/complete")
        self.bodies.append(copy.deepcopy(json_body))
        return self.script.pop(0)


def call(name, args, id_="c1"):
    return {"content": "", "tool_calls": [{"id": id_, "name": name, "arguments": args}], "usage": {"total_tokens": 5}}


def final(text):
    return {"content": text, "tool_calls": [], "usage": {"total_tokens": 3}}


def agent(tmp_path, script, answers=(), **kw):
    replies = iter(answers)
    approvals = Approvals(ask=lambda _p: next(replies), **kw)
    return CodingAgent(FakeClient(script), tmp_path, approvals=approvals, out=lambda *_: None)


def test_paths_cannot_escape_the_project(tmp_path: Path):
    ws = Workspace(tmp_path.resolve())
    for bad in ("../x", "/etc/passwd", ".git/config"):
        with pytest.raises(ToolError):
            ws.resolve(bad)
    (tmp_path / "link").symlink_to("/etc")
    with pytest.raises(ToolError):
        ws.resolve("link/passwd")


def test_edit_needs_approval_and_undo_restores(tmp_path: Path):
    f = tmp_path / "app.py"
    f.write_text("x = 1\n")
    a = agent(tmp_path, [call("edit_file", {"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"}), final("done")], answers=["n"])
    assert a.turn("change x") == "done"
    assert f.read_text() == "x = 1\n"
    assert "Declined" in a.client.bodies[1]["messages"][-1]["content"]

    a = agent(tmp_path, [call("edit_file", {"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"}), final("done")], answers=["y"])
    a.turn("change x")
    assert f.read_text() == "x = 2\n"
    assert a.ws.undo().startswith("Reverted") and f.read_text() == "x = 1\n"


def test_commands_and_secret_reads(tmp_path: Path):
    (tmp_path / ".env").write_text("API_KEY=supersecret\n")
    a = agent(tmp_path, [call("read_file", {"path": ".env"}), final("ok")], answers=["n"], auto_edit=True, allow_commands=True)
    a.turn("read env")
    assert "supersecret" not in str(a.client.bodies[1]["messages"])
    a = agent(tmp_path, [call("run_command", {"command": "echo hi"}), final("ok")], allow_commands=True)
    a.turn("run")
    assert "exit code 0\nhi" in a.client.bodies[1]["messages"][-1]["content"]
    # Non-interactive without auto approval: declined, never executed.
    a = agent(tmp_path, [call("run_command", {"command": "touch made"}), final("ok")], interactive=False)
    a.turn("run")
    assert not (tmp_path / "made").exists()


def test_search_and_read(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text("def hello():\n    return 1\n")
    ws = Workspace(tmp_path.resolve())
    assert "src/m.py:1: def hello():" in ws.search(r"def \w+")
    assert "    2      return 1" in ws.read_file("src/m.py")
