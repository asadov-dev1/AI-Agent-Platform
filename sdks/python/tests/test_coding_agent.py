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


# --- streaming, sessions, destructive actions, multi-file editing -------------------------------
from types import SimpleNamespace

from aiagent_platform.code_sessions import SessionStore
from aiagent_platform.errors import ConnectionFailed


class StreamClient(FakeClient):
    base_url = "http://x"

    def __init__(self, script, fail_first=False):
        super().__init__(script)
        self.fail_first = fail_first

    def post_sse(self, path, body):
        assert path == "/api/v1/agent-runtime/stream"
        if self.fail_first:
            self.fail_first = False
            raise ConnectionFailed("reset")
        self.bodies.append(copy.deepcopy(body))
        result = self.script.pop(0)
        yield SimpleNamespace(event="segment", data={})
        for ch in result.get("content", ""):
            yield SimpleNamespace(event="delta", data={"text": ch})
        yield SimpleNamespace(event="done", data=result)


def test_streaming_with_reconnect(tmp_path: Path, monkeypatch):
    events = []
    client = StreamClient([final("hello")], fail_first=True)
    a = CodingAgent(client, tmp_path, emit=lambda k, d: events.append((k, d)), out=lambda *_: None)
    monkeypatch.setattr(a.cancel, "wait", lambda _t: False)  # no real backoff sleep
    assert a.turn("hi") == "hello"
    assert "".join(d["text"] for k, d in events if k == "text_delta") == "hello"
    assert any(k == "warning" for k, _ in events)


def test_destructive_always_asks_and_multi_edit_delete_undo(tmp_path: Path):
    (tmp_path / "keep").write_text("x")
    a = agent(tmp_path, [call("run_command", {"command": "rm -rf keep"}), final("ok")], answers=["n"], allow_commands=True)
    a.turn("clean")
    assert (tmp_path / "keep").exists()

    f = tmp_path / "m.py"
    f.write_text("a = 1\nb = 2\n")
    a = agent(tmp_path, [call("edit_file", {"path": "m.py", "edits": [{"old_text": "a = 1", "new_text": "a = 10"},
                                                                          {"old_text": "b = 2", "new_text": "b = 20"}]}),
                         call("delete_file", {"path": "keep"}, "c2"), final("ok")], answers=["y"], auto_edit=True)
    a.turn("edit")
    assert f.read_text() == "a = 10\nb = 20\n" and not (tmp_path / "keep").exists()
    assert "#2" in a.ws.history()
    a.ws.undo(); a.ws.undo()
    assert (tmp_path / "keep").read_text() == "x" and f.read_text() == "a = 1\nb = 2\n"


def test_git_tool_is_read_only(tmp_path: Path):
    ws = Workspace(tmp_path.resolve())
    for bad in (["push"], ["reset", "--hard"], ["branch", "-D", "main"], ["diff", "--output=x"]):
        with pytest.raises(ToolError):
            ws.git(bad)


def test_sessions_persist_and_isolate(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path / "cfg"))
    proj = tmp_path / "p"; proj.mkdir()
    (proj / "f.txt").write_text("one\n")
    store = SessionStore(proj.resolve(), base_url="http://x", account="1")
    a = agent(proj, [call("write_file", {"path": "f.txt", "content": "two\n"}), final("done")], auto_edit=True)
    a.on_save = lambda: store.save(a.session_id, a.snapshot())
    a.turn("change f")
    assert [s.id for s in store.list()] == [a.session_id]
    assert SessionStore(proj.resolve(), base_url="http://x", account="2").list() == []  # other user
    b = agent(proj, [])
    assert b.restore(store.load(a.session_id[:6]), a.session_id) == []
    assert b.messages[-1]["content"] == "done" and b.ws.undo().startswith("Reverted")
    assert (proj / "f.txt").read_text() == "one\n"
    store.rename(a.session_id, "renamed")
    assert store.list()[0].title == "renamed"
    store.delete(a.session_id)
    assert store.list() == []
