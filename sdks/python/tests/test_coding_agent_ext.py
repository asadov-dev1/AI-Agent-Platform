"""aiagent code: real shell semantics, background processes, patches,
symbol lookup, hooks, custom commands, skills, MCP client, checkpoints and
subagents."""
import json
import sys
import time
from pathlib import Path

import pytest

from aiagent_platform.code_ext import CodeConfig, Extensions
from aiagent_platform.code_patch import PatchError, apply_file, parse
from aiagent_platform.coding_agent import Approvals, CodingAgent, Workspace
from tests.test_coding_agent import FakeClient, call, final

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell syntax")


def agent(root, script, answers=(), ext=None, **kw):
    replies = iter(answers)
    return CodingAgent(FakeClient(script), root, approvals=Approvals(ask=lambda _p: next(replies), **kw),
                       out=lambda *_: None, emit=lambda *_: None, ext=ext)


@posix
def test_shell_pipes_env_cwd_and_streaming(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    ws = Workspace(tmp_path.resolve())
    lines = []
    out = ws.run("printf 'b\\na\\n' | sort > sorted.txt && cat sorted.txt && echo $FOO", on_output=lines.append, env={"FOO": "bar"})
    assert out.startswith("exit code 0") and lines == ["a", "b", "bar"]
    assert "cwd sub" in ws.run("cd sub")
    assert ws.run("pwd").rstrip().endswith("/sub")
    ws.run("cd /")  # leaving the project resets to the root
    assert ws.shell.cwd == tmp_path.resolve()
    assert ws.run("exit 3").startswith("exit code 3")
    assert ws.run("cat", stdin="hello").endswith("hello")
    assert "timed out" in ws.run("sleep 5", timeout=1)


@posix
def test_background_process(tmp_path: Path):
    ws = Workspace(tmp_path.resolve())
    started = ws.shell.start_background("for i in 1 2 3; do echo tick$i; sleep 0.2; done; sleep 30")
    assert "background process 1" in started
    time.sleep(0.8)
    assert "tick3" in started + ws.shell.read_background(1)
    assert "stopped" in ws.shell.kill_background(1)
    time.sleep(0.2)
    assert "exited" in ws.shell.list_background()


def test_patch_apply_with_offset_and_new_file():
    patch = """--- a/m.py
+++ b/m.py
@@ -1,3 +1,3 @@
 def f():
-    return 1
+    return 2
 
--- /dev/null
+++ b/new.txt
@@ -0,0 +1 @@
+hello
"""
    files = parse(patch)
    assert apply_file("# moved\n# down\ndef f():\n    return 1\n\nx = 1\n", files[0]) == "# moved\n# down\ndef f():\n    return 2\n\nx = 1\n"
    assert apply_file(None, files[1]) == "hello\n"
    with pytest.raises(PatchError):
        apply_file("nothing here\n", files[0])


def test_apply_patch_tool_symbols_and_rewind(tmp_path: Path):
    (tmp_path / "m.py").write_text("def compute(x):\n    return x\n\nprint(compute(1))\n")
    ws = Workspace(tmp_path.resolve())
    assert "m.py:1:" in ws.find_symbol("compute")
    assert ws.find_references("compute").count("m.py") == 2
    patch = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def compute(x):\n-    return x\n+    return x * 2\n"
    a = agent(tmp_path, [call("apply_patch", {"patch": patch}), final("done"), final("second")], auto_edit=True)
    a.turn("double it")
    assert "x * 2" in (tmp_path / "m.py").read_text()
    a.turn("another prompt")
    assert len(a.checkpoints) == 2
    assert "Rewound" in a.rewind(1)
    assert "x * 2" not in (tmp_path / "m.py").read_text() and len(a.messages) == 1


def test_hooks_custom_commands_skills_and_trust(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path / "cfg"))
    root = tmp_path / "p"; (root / ".aiagent" / "commands").mkdir(parents=True)
    (root / ".aiagent" / "skills" / "deploy").mkdir(parents=True)
    (root / ".aiagent" / "skills" / "deploy" / "SKILL.md").write_text("---\nname: deploy\ndescription: How to deploy\n---\nStep 1")
    (root / ".aiagent" / "commands" / "fix.md").write_text("---\ndescription: fix an issue\n---\nFix issue $ARGUMENTS now")
    hook = f'{sys.executable} -c "import sys; sys.stderr.write(\'no commands today\'); sys.exit(2)"'
    (root / ".aiagent" / "config.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "run_command", "command": hook}]}}))
    cfg = CodeConfig.load(root.resolve())
    assert not cfg.project_trusted and cfg.get("hooks") is None  # untrusted project config cannot run programs
    cfg.trust_project()
    cfg = CodeConfig.load(root.resolve())
    ext = Extensions(root.resolve(), cfg); ext.start()
    assert ext.expand_command("fix", "#12") == "Fix issue #12 now"
    assert "deploy" in ext.skills()
    a = agent(root, [call("run_command", {"command": "echo hi"}), final("ok")], ext=ext, allow_commands=True)
    a.turn("run")
    assert "Blocked by a project hook: no commands today" in a.client.bodies[1]["messages"][-1]["content"]
    assert "deploy: How to deploy" in a.messages[0]["content"]


MCP_SERVER = r'''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    m = msg["method"]
    if m == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "t", "version": "1"}}
    elif m == "tools/list":
        res = {"tools": [{"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]}
    else:
        res = {"content": [{"type": "text", "text": "echo: " + msg["params"]["arguments"]["text"]}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
'''


def test_mcp_client_tools_need_approval(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "cfg").mkdir()
    server = tmp_path / "srv.py"; server.write_text(MCP_SERVER)
    (tmp_path / "cfg" / "code.json").write_text(json.dumps({"mcpServers": {"t": {"command": sys.executable, "args": [str(server)]}}}))
    root = tmp_path / "p"; root.mkdir()
    ext = Extensions(root.resolve(), CodeConfig.load(root.resolve())); ext.start()
    try:
        assert "mcp__t__echo" in ext.tool_map
        a = agent(root, [call("mcp__t__echo", {"text": "hi"}), final("ok")], answers=["y"], ext=ext)
        a.turn("echo")
        assert a.client.bodies[1]["messages"][-1]["content"] == "echo: hi"
        assert any(t["function"]["name"] == "mcp__t__echo" for t in a.client.bodies[0]["tools"])
    finally:
        ext.stop()


def test_subagent_is_read_only(tmp_path: Path):
    (tmp_path / "a.py").write_text("x = 1\n")
    script = [call("delegate", {"tasks": ["find x"]}),
              call("write_file", {"path": "evil.txt", "content": "x"}, "s1"),  # subagent tries to write
              final("x is in a.py"), final("summary")]
    a = agent(tmp_path, script, auto_edit=True)
    assert a.turn("investigate") == "summary"
    assert not (tmp_path / "evil.txt").exists()
    assert "x is in a.py" in a.client.bodies[3]["messages"][-1]["content"]
    assert {t["function"]["name"] for t in a.client.bodies[1]["tools"]} <= {"list_files", "find_files", "read_file", "search", "outline", "find_symbol", "find_references", "git"}
