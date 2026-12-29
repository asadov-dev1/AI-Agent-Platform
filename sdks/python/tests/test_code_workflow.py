"""Self-improvement workflow: the project index, project knowledge, focused
checks, propose/approve/apply and task-aware model roles."""
import sys
from pathlib import Path

import pytest

from aiagent_platform.code_checks import detect as detect_checks
from aiagent_platform.code_index import ProjectIndex
from aiagent_platform.code_memory import ProjectMemory
from aiagent_platform.coding_agent import Approvals, CodingAgent
from test_coding_agent import FakeClient, call, final

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell syntax")


def agent(root, script, answers=(), lsp_config=None, **kw):
    replies = iter(answers)
    return CodingAgent(FakeClient(script), root, approvals=Approvals(ask=lambda _p: next(replies), **kw),
                       out=lambda *_: None, emit=lambda *_: None, lsp_config=lsp_config)


def test_index_is_incremental_and_skips_secrets(tmp_path: Path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def alpha():\n    return 1\n\nfrom pkg.b import beta\n")
    (tmp_path / "pkg" / "b.py").write_text("def beta():\n    return 2\n")
    (tmp_path / "pkg" / "a_test.py").write_text("from pkg.a import alpha\n")
    (tmp_path / "credentials.json").write_text('{"api_key": "not-indexed"}\n')
    idx = ProjectIndex(tmp_path)
    stats = idx.refresh()
    assert stats["added"] == 3 and "credentials.json" not in idx.files
    assert idx.definitions("alpha") == [("pkg/a.py", 1, "def")]
    assert "pkg/b.py" in idx.related("pkg/a.py")
    assert "pkg/a_test.py" in idx.tests_for(["pkg/a.py"])
    assert idx.rank("beta")[0] == "pkg/b.py"

    (tmp_path / "pkg" / "a.py").write_text("def alpha():\n    return 10\n")  # size changed
    stats = idx.refresh()
    assert stats.get("updated") == 1 and stats.get("added", 0) == 0
    (tmp_path / "pkg" / "b.py").unlink()
    stats = idx.refresh()
    assert stats.get("removed") == 1 and "pkg/b.py" not in idx.files
    # Reloading from disk keeps the index (it lives in the config dir).
    assert "pkg/a.py" in ProjectIndex(tmp_path).files


def test_project_memory_is_project_scoped_and_refuses_secrets(tmp_path: Path):
    mem = ProjectMemory(tmp_path)
    mem.add("convention", "Tests use pytest and live under tests/", files=["tests/test_a.py"])
    mem.add("failure", "Ruff fails on unused imports in app/api", tags=["lint"])
    assert mem.relevant("how do I run the tests", files=["tests/test_a.py"])[0]["kind"] == "convention"
    assert "unused imports" in mem.format(mem.relevant("ruff lint failure"))
    with pytest.raises(ValueError):
        mem.add("note", "password = hunter2-super-secret")
    assert not (tmp_path / ".aiagent").exists()  # knowledge never lands in the repository
    assert ProjectMemory(tmp_path).entries  # and it persists per project


def test_focused_checks_are_detected_from_the_project(tmp_path: Path):
    (tmp_path / "mod.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text("from mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    idx = ProjectIndex(tmp_path)
    idx.refresh()
    checks = detect_checks(tmp_path, idx, ["mod.py"])
    kinds = {c.kind for c in checks}
    assert "syntax" in kinds
    if any("pytest" in c.command for c in checks):  # only when pytest is importable
        check = next(c for c in checks if c.name == "pytest")
        assert "tests/test_mod.py" in check.command
    assert detect_checks(tmp_path, idx, ["mod.py"], ["types"]) == [] or all(
        c.kind == "types" for c in detect_checks(tmp_path, idx, ["mod.py"], ["types"]))


def test_pytest_check_is_not_given_javascript_tests(tmp_path: Path):
    from aiagent_platform.code_checks import _can_import, python_exe

    (tmp_path / "mod.py").write_text("x = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "config.test.js").write_text("// js test\n")
    (tmp_path / "test_mod.py").write_text("def test_mod():\n    assert True\n")
    if not _can_import(python_exe(tmp_path), "pytest"):
        pytest.skip("pytest is not importable for the project interpreter")

    class Index:
        def tests_for(self, _rels):
            # The index maps tests by file name, so a Python module also
            # matches a same-named JavaScript test.
            return ["test_mod.py", "tests/config.test.js"]

    checks = detect_checks(tmp_path, Index(), ["mod.py"])
    pytest_check = next(c for c in checks if c.name == "pytest")
    # Passing a .js file makes pytest exit 4 ("not found") before running any test.
    assert "test_mod.py" in pytest_check.command
    assert "config.test.js" not in pytest_check.command


def test_pytest_runs_where_the_test_project_is_configured(tmp_path: Path):
    from aiagent_platform.code_checks import _can_import, python_exe

    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    sub = tmp_path / "sdks" / "pkg"
    sub.mkdir(parents=True)
    (sub / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    (sub / "mod.py").write_text("x = 1\n")
    (sub / "tests").mkdir()
    (sub / "tests" / "test_mod.py").write_text("def test_x():\n    assert True\n")
    if not _can_import(python_exe(tmp_path), "pytest"):
        pytest.skip("pytest is not importable for the project interpreter")

    checks = detect_checks(tmp_path, None, ["sdks/pkg/mod.py", "sdks/pkg/tests/test_mod.py"], ["tests"])
    check = next(c for c in checks if c.name == "pytest")
    # The subproject's pythonpath only applies when pytest runs from it.
    assert f"cd {sub}" in check.command
    assert "tests/test_mod.py" in check.command and "sdks/pkg/tests/test_mod.py" not in check.command


def test_remember_tool_reports_saved_knowledge(tmp_path: Path):
    a = agent(tmp_path, [])
    reply = a.execute("remember", {"fact": "Focused checks run with pytest from the project root",
                                   "kind": "convention", "files": ["tests/test_mod.py"]})
    # Emitting the "memory" event must not reuse the event's own "kind" field:
    # that turned a successful save into an "invalid argument" error.
    assert reply.startswith("Saved to project knowledge (convention")
    assert a.mem.entries[-1]["kind"] == "convention"


def test_deleted_files_are_not_parsed(tmp_path: Path):
    (tmp_path / "gone.py").write_text("x = 1\n")
    idx = ProjectIndex(tmp_path)
    idx.refresh()
    (tmp_path / "gone.py").unlink()
    assert detect_checks(tmp_path, idx, ["gone.py"], ["syntax"]) == []


def test_proposal_shows_a_diff_and_changes_nothing_until_approved(tmp_path: Path):
    target = tmp_path / "app.py"
    target.write_text("x = 1\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), final("proposed")], auto_edit=True)
    assert a.turn("improve") == "proposed"
    assert target.read_text() == "x = 1\n"          # a proposal never edits
    assert a.proposal and a.proposal["files"] == ["app.py"]

    # Declining the approval keeps the file and clears the proposal.
    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), call("apply_proposal", {}, "c2"), final("no")],
              answers=["n"], auto_edit=True)
    a.turn("improve")
    assert target.read_text() == "x = 1\n" and a.proposal is None

    # Approving applies it; the change is recorded for /undo.
    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), call("apply_proposal", {}, "c2"), final("done")],
              answers=["y"])
    a.turn("improve")
    assert target.read_text() == "x = 2\n"
    assert a.ws.undo().startswith("Reverted") and target.read_text() == "x = 1\n"


def test_a_patch_that_changes_nothing_is_rejected(tmp_path: Path):
    target = tmp_path / "app.py"
    target.write_text("x = 1\ny = 2\n")
    # Context-only hunk: parses and "applies", but the content is identical.
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n x = 1\n y = 2\n"
    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), final("done")])
    assert a.turn("improve") == "done"
    assert a.proposal is None                     # nothing to review
    assert "does not change anything" in str(a.client.bodies[-1]["messages"])
    assert target.read_text() == "x = 1\ny = 2\n"


def test_a_failed_turn_does_not_leave_a_pending_proposal(tmp_path: Path):
    from aiagent_platform.errors import APIError

    target = tmp_path / "app.py"
    target.write_text("x = 1\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

    class FailingClient(FakeClient):
        def request(self, method, path, json_body=None, **_):
            if not self.script:
                raise APIError(400, "provider_error", "bad request")
            return super().request(method, path, json_body)

    a = CodingAgent(FailingClient([call("propose_patch", {"patch": patch})]), tmp_path,
                    approvals=Approvals(ask=lambda _p: "n"), out=lambda *_: None)
    with pytest.raises(APIError):
        a.turn("improve")
    # The proposal belonged to the rolled-back conversation and must not be
    # left behind for a later, context-free approval.
    assert a.proposal is None
    assert target.read_text() == "x = 1\n"


def test_resuming_a_session_shows_the_pending_proposal(tmp_path: Path):
    target = tmp_path / "app.py"
    target.write_text("x = 1\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), final("proposed")])
    a.turn("improve")
    assert a.proposal is not None

    events: list[tuple[str, dict]] = []
    b = CodingAgent(FakeClient([]), tmp_path, approvals=Approvals(ask=lambda _p: "n"), out=lambda *_: None,
                    emit=lambda kind, d: events.append((kind, d)))
    b.restore(a.snapshot(), a.session_id)
    shown = [d for kind, d in events if kind == "proposal"]
    # Approval must never be asked for a diff the user can no longer see.
    assert shown and shown[-1]["diff"] == a.proposal["diff"] and shown[-1]["files"] == ["app.py"]


def test_json_resume_prints_the_pending_proposal_as_a_json_event(tmp_path: Path, capsys):
    import json as jsonlib

    from aiagent_platform import code_app
    from aiagent_platform.cli import build_parser
    from aiagent_platform.code_sessions import SessionStore

    target = tmp_path / "app.py"
    target.write_text("x = 1\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    a = agent(tmp_path, [call("propose_patch", {"patch": patch}), final("proposed")])
    a.turn("improve")
    assert a.proposal is not None

    class JsonClient(FakeClient):
        base_url = "http://x"

    SessionStore(tmp_path, base_url="http://x", account="").save(a.session_id, a.snapshot())
    args = build_parser().parse_args(["code", "--dir", str(tmp_path), "--resume", a.session_id,
                                      "--output", "json", "--no-stream", "continue"])
    assert code_app.run(args, JsonClient([final("continued")])) == 0
    events = [jsonlib.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    # Scripting consumers get one JSON object per line, including the diff
    # re-shown on resume; human-readable text before the first event would
    # break them.
    proposals = [e for e in events if e["event"] == "proposal"]
    assert proposals and proposals[0]["files"] == ["app.py"]
    assert events[-1]["event"] == "result" and events[-1]["text"] == "continued"


def test_rewind_drops_a_proposal_made_after_the_checkpoint(tmp_path: Path):
    target = tmp_path / "app.py"
    target.write_text("x = 1\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    a = agent(tmp_path, [])
    cp = a.checkpoint("before the change")
    a.execute("propose_patch", {"patch": patch})
    assert a.proposal is not None
    a.rewind(cp["id"])
    assert a.proposal is None
    assert target.read_text() == "x = 1\n"


def test_turn_uses_index_memory_and_roles_then_saves_the_outcome(tmp_path: Path):
    (tmp_path / "frobnicator.py").write_text("def frobnicate():\n    return 1\n")
    a = agent(tmp_path, [final("ok")])
    a.mem.add("convention", "The frobnicator is configured through config.toml")
    a.turn("fix the frobnicator")
    body = a.client.bodies[0]
    assert body.get("role") == "coding"          # task-aware model selection
    prompt = body["messages"][-1]["content"]
    assert "frobnicator.py" in prompt and "config.toml" in prompt
    assert body["messages"][0]["content"].count("project_map") >= 1

    a = agent(tmp_path, [final("ok")])
    a.planning_turn = True
    a.turn("plan an improvement")
    assert a.client.bodies[0].get("role") == "planning"


@posix
def test_checks_run_from_the_project_root_even_after_cd(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    a = agent(tmp_path, [])
    a.ws.shell.cwd = tmp_path / "sub"
    command = a._in_project_root("pytest -q")
    assert command.startswith("cd ") and str(tmp_path) in command and command.endswith("pytest -q")
    a.ws.shell.cwd = tmp_path
    assert a._in_project_root("pytest -q") == "pytest -q"


@posix
def test_repeated_failing_command_is_stopped(tmp_path: Path):
    script = [call("run_command", {"command": "exit 3"}, "c1"),
              call("run_command", {"command": "exit 3"}, "c2"),
              call("run_command", {"command": "exit 3"}, "c3"), final("done")]
    a = agent(tmp_path, script, allow_commands=True)
    a.turn("try")
    last_turn = str(a.client.bodies[-1]["messages"])
    assert "Do not run it again unchanged" in last_turn


def test_outcome_is_saved_with_real_check_results(tmp_path: Path):
    (tmp_path / "a.py").write_text("x = 1\n")
    a = agent(tmp_path, [])
    a._turn_changed = ["a.py"]
    a._turn_title = "small improvement"
    a._turn_checks = [{"name": "pytest", "command": "pytest -q", "exit": 0, "ok": True}]
    a._remember_outcome()
    assert a.mem.entries[-1]["kind"] == "success" and "pytest passed" in a.mem.entries[-1]["text"]
    a._turn_checks = [{"name": "ruff", "command": "ruff check", "exit": 1, "ok": False}]
    a._remember_outcome()
    assert a.mem.entries[-1]["kind"] == "failure" and "FAILED" in a.mem.entries[-1]["text"]


def test_improvement_evidence_redacts_credentials(tmp_path: Path):
    from aiagent_platform.code_improve import _redact

    text = _redact('api_key = "sk-abcdefghijklmnop"  # TODO: rotate')
    assert "sk-abcdefghijklmnop" not in text and "TODO" in text


def test_update_command_exists_without_changing_anything():
    from aiagent_platform.cli import build_parser

    args = build_parser().parse_args(["update", "--check"])
    assert args.fn.__name__ == "cmd_update" and args.check and not args.yes


def test_a_platform_without_role_routing_keeps_working(tmp_path: Path):
    from aiagent_platform.errors import APIError

    class NoRoles(FakeClient):
        def request(self, method, path, json_body=None, **_):
            assert (method, path) == ("POST", "/api/v1/agent-runtime/complete")
            self.bodies.append(dict(json_body or {}))
            if "role" in (json_body or {}):
                raise APIError(400, "validation_error", "unknown field")  # no mention of 'role'
            return final("works")

    client = NoRoles([])
    a = CodingAgent(client, tmp_path, approvals=Approvals(ask=lambda _p: "n"), out=lambda *_: None,
                    emit=lambda *_: None)
    assert a.turn("do something") == "works"
    assert [b.get("role") for b in client.bodies] == ["coding", None]  # retried once without the role
    assert a.roles_supported is False
    a.turn("ask again")
    assert "role" not in client.bodies[-1]  # and it stays off


@posix
def test_turn_runs_focused_checks_and_saves_success(tmp_path: Path):
    events: list[tuple[str, dict]] = []
    script = [call("write_file", {"path": "mod.py", "content": "x = 1\n"}, "c1"),
              call("run_checks", {}, "c2"), final("done")]
    a = CodingAgent(FakeClient(script), tmp_path, approvals=Approvals(auto_edit=True, allow_commands=True,
                                                                      interactive=False),
                    out=lambda *_: None, emit=lambda kind, d: events.append((kind, d)))
    assert a.turn("make mod") == "done"
    assert a._turn_checks and a._turn_checks[0]["name"] == "syntax" and a._turn_checks[0]["ok"] is True
    assert a.mem.entries[-1]["kind"] == "success" and "syntax passed" in a.mem.entries[-1]["text"]
    checks = [d for kind, d in events if kind == "checks"]
    assert checks and checks[0]["checks"][0]["kind"] == "syntax"
    # The edit result told the model which focused checks were detected.
    tool_messages = [m["content"] for m in a.messages if m.get("role") == "tool"]
    assert any("Focused checks detected" in m for m in tool_messages)


@posix
def test_run_checks_records_a_failing_check(tmp_path: Path):
    (tmp_path / "broken.py").write_text("def broken(:\n")
    a = agent(tmp_path, [], allow_commands=True)
    out = a.execute("run_checks", {"files": ["broken.py"], "kinds": ["syntax"]})
    assert "=== syntax (syntax)" in out and "exit code 1" in out
    assert a._turn_checks[-1]["name"] == "syntax" and a._turn_checks[-1]["ok"] is False


def test_run_checks_without_changed_files_reports_that(tmp_path: Path):
    a = agent(tmp_path, [])
    out = a.execute("run_checks", {})
    assert "No files were changed in this turn" in out


def test_lsp_command_reports_status_and_restarts(tmp_path: Path):
    from aiagent_platform.code_app import Commands

    a = agent(tmp_path, [], lsp_config={"python": {"command": ["aiagent-no-such-lsp"], "extensions": [".py"]}})
    commands = Commands(a, a.client, None, confirm=lambda _q: True)
    assert "/lsp" in commands.names()
    status = commands.handle("/lsp")
    assert "python" in status and "not installed" in status
    assert "will start again" in commands.handle("/lsp restart python")
    assert "Unknown language" in commands.handle("/lsp restart cobol")
    assert "Usage: /lsp" in commands.handle("/lsp bogus")
    assert a.execute("lsp_diagnostics", {"path": "missing.py"}).startswith("Error: No such file")


def test_lsp_tools_report_missing_server_and_refuse_secret_files(tmp_path: Path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("API_KEY=x\n")
    a = agent(tmp_path, [], lsp_config={"python": {"command": ["aiagent-no-such-lsp"], "extensions": [".py"]}})
    out = a.execute("lsp_diagnostics", {"path": "app.py"})
    assert out.startswith("Error:") and "No python language server found" in out
    secret = a.execute("lsp_hover", {"path": ".env", "line": 1})
    assert "Refusing to send credential-like file" in secret


FAKE_LSP_SERVER = r'''
import json
import sys


def read_message():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        key, _, value = line.decode("ascii").partition(":")
        headers[key.lower()] = value.strip()
    body = sys.stdin.buffer.read(int(headers["content-length"]))
    return json.loads(body)


def send(message):
    data = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data)
    sys.stdout.buffer.flush()


while True:
    msg = read_message()
    if msg is None:
        break
    mid, method = msg.get("id"), msg.get("method")
    params = msg.get("params") or {}
    uri = (params.get("textDocument") or {}).get("uri", "")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {}}})
    elif method in ("textDocument/didOpen", "textDocument/didChange"):
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {
            "uri": uri, "diagnostics": [{"range": {"start": {"line": 0, "character": 0},
                                                   "end": {"line": 0, "character": 1}},
                                          "severity": 1, "message": "fake error", "source": "fake"}]}})
    elif method == "textDocument/definition":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 4}}}]})
    elif method == "textDocument/references":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 12}}}]})
    elif method == "textDocument/hover":
        send({"jsonrpc": "2.0", "id": mid, "result": {"contents": {"value": "hover text"}}})
    elif method == "textDocument/documentSymbol":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "old_name", "kind": 12,
             "selectionRange": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 12}}}]})
    elif method == "workspace/symbol":
        send({"jsonrpc": "2.0", "id": mid, "result": []})
    elif method == "textDocument/rename":
        send({"jsonrpc": "2.0", "id": mid, "result": {"changes": {uri: [
            {"range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 12}},
             "newText": params.get("newName", "")}]}}})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": mid, "result": None})
    elif method == "exit":
        break
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "result": None})
'''


def test_lsp_round_trip_diagnostics_navigation_hover_symbols_and_rename(tmp_path: Path):
    server = tmp_path / "fake_lsp.py"
    server.write_text(FAKE_LSP_SERVER, encoding="utf-8")
    target = tmp_path / "app.py"
    target.write_text("def old_name():\n    return 1\n", encoding="utf-8")
    lsp_config = {"python": {"command": [sys.executable, str(server)], "extensions": [".py"], "id": "python"}}
    a = agent(tmp_path, [], answers=["y"], lsp_config=lsp_config)
    try:
        diagnostics = a.execute("lsp_diagnostics", {"path": "app.py"})
        assert "app.py:1:1: error: fake error [fake]" in diagnostics
        assert a.execute("lsp_definition", {"path": "app.py", "line": 1, "symbol": "old_name"}).startswith("app.py:1:1:")
        references = a.execute("lsp_references", {"path": "app.py", "line": 1, "symbol": "old_name"})
        assert "app.py:1:5:" in references
        assert a.execute("lsp_hover", {"path": "app.py", "line": 1, "column": 5}) == "hover text"
        symbols = a.execute("lsp_symbols", {"path": "app.py"})
        assert "function old_name" in symbols and "line 1" in symbols
        assert "No symbols found" in a.execute("lsp_workspace_symbols", {"query": "old", "path": "app.py"})

        # Rename previews the diff and needs approval, then is undoable like any edit.
        result = a.execute("rename_symbol", {"path": "app.py", "line": 1, "symbol": "old_name",
                                             "new_name": "renamed"})
        assert result.startswith("Renamed to renamed.") and target.read_text().startswith("def renamed():")
        assert a.ws.undo().startswith("Reverted") and target.read_text().startswith("def old_name():")
    finally:
        a.close()


def test_lsp_rename_declined_changes_nothing(tmp_path: Path):
    server = tmp_path / "fake_lsp.py"
    server.write_text(FAKE_LSP_SERVER, encoding="utf-8")
    target = tmp_path / "app.py"
    target.write_text("def old_name():\n    return 1\n", encoding="utf-8")
    lsp_config = {"python": {"command": [sys.executable, str(server)], "extensions": [".py"], "id": "python"}}
    a = agent(tmp_path, [], answers=["n"], lsp_config=lsp_config)
    try:
        result = a.execute("rename_symbol", {"path": "app.py", "line": 1, "symbol": "old_name",
                                             "new_name": "renamed"})
        assert "Declined by the user" in result
        assert target.read_text().startswith("def old_name():")
        assert not a.ws.changes
    finally:
        a.close()


def test_lsp_position_rejects_invalid_line_and_missing_symbol(tmp_path: Path):
    (tmp_path / "app.py").write_text("x = 1\n")
    a = agent(tmp_path, [])
    assert "positive integer" in a.execute("lsp_hover", {"path": "app.py", "line": "abc"})
    assert "1 or greater" in a.execute("lsp_hover", {"path": "app.py", "line": 0})
    assert "must not be empty" in a.execute("lsp_workspace_symbols", {"query": "  ", "path": "app.py"})
