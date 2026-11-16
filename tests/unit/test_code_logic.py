"""AI Coding Environment: the pure logic -- path/secret rules, git URL and
branch validation, a real hardened git runner on a local repository,
parsing, static review, run profiles, token encryption and the planner."""
import os
import subprocess
from pathlib import Path

import pytest

from app.agents.code_planner import plan_coding_task
from app.code import git as gitlib
from app.code import workspace as ws
from app.code.crypto import TokenCryptoError, decrypt_token, encrypt_token, token_hint
from app.code.parsing import Import, chunk_lines, parse_javascript, parse_python, resolve_import
from app.code.paths import UnsafePathError, is_secret_file, is_sensitive_path, normalize_relative, resolve_in_root
from app.code.review_static import analyze_change, parse_diff, verdict_for
from app.code.runner import RunProfileError, build_run_spec
from app.core.config import get_settings

HOSTS = frozenset({"github.com", "gitlab.com"})


# --- paths -------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["", "/etc/passwd", "../x", "a/../b", "a//b", "a/./b", ".git/config", "a/.git/x", "a\\b", "a\x00b", "~/x", "x" * 500])
def test_unsafe_paths_rejected(bad):
    with pytest.raises(UnsafePathError):
        normalize_relative(bad)


def test_resolve_blocks_symlink_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("outside")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    (root / "dirlink").symlink_to(tmp_path)
    with pytest.raises(UnsafePathError):
        resolve_in_root(root, "link")
    with pytest.raises(UnsafePathError):
        resolve_in_root(root, "dirlink/secret.txt")
    (root / "real.txt").write_text("ok")
    (root / "inlink").symlink_to(root / "real.txt")  # in-root links are refused too
    with pytest.raises(UnsafePathError):
        ws.read_text(root, "inlink", 1000)
    assert ws.read_text(root, "real.txt", 1000)[0] == "ok"


def test_secret_and_sensitive_classification():
    assert is_secret_file(".env") and is_secret_file("config/.env.production") and is_secret_file("keys/id_rsa")
    assert not is_secret_file(".env.example") and not is_secret_file("app/main.py")
    assert is_sensitive_path(".github/workflows/ci.yml") and is_sensitive_path("Dockerfile") and is_sensitive_path("app/auth/login.py")
    assert not is_sensitive_path("app/utils/strings.py")


def test_workspace_write_read_edit_rules(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    assert ws.write_text(root, "pkg/a.py", "x = 1\n", 1000) == 6
    assert ws.read_text(root, "pkg/a.py", 1000)[0] == "x = 1\n"
    for bad in (".env", "pkg/.env.local", ".git/hooks/pre-commit", "../escape.py", "/abs.py"):
        with pytest.raises((ws.WorkspaceError, UnsafePathError)):
            ws.write_text(root, bad, "x", 1000)
    with pytest.raises(ws.WorkspaceError):
        ws.write_text(root, "big.py", "x" * 2000, 1000)
    with pytest.raises(ws.WorkspaceError):
        ws.write_text(root, "nul.py", "a\x00b", 1000)
    (root / ".env").write_text("TOKEN=abc")
    with pytest.raises(ws.WorkspaceError):
        ws.read_text(root, ".env", 1000)
    files, _ = ws.scan_files(root, 100, 1000)
    assert [f.path for f in files] == ["pkg/a.py"]  # secrets are never scanned/indexed


def test_remove_tree_refuses_outside_root(tmp_path):
    (tmp_path / "a").mkdir()
    with pytest.raises(ws.WorkspaceError):
        ws.remove_tree(tmp_path, tmp_path)
    with pytest.raises(ws.WorkspaceError):
        ws.remove_tree(Path("/tmp"), tmp_path)


# --- git URL/branch validation -----------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://github.com/a/b", "ssh://git@github.com/a/b", "file:///etc", "git@github.com:a/b.git",
    "https://user:pw@github.com/a/b", "https://evil.com/a/b", "https://github.com:8443/a/b",
    "https://github.com/a", "https://github.com/a/b?x=1", "https://github.com/a/../b", "https://github.com.evil.com/a/b",
    "https://127.0.0.1/a/b", "ext::sh -c id", "-oProxyCommand=x",
])
def test_remote_url_rejected(url):
    with pytest.raises(gitlib.GitError):
        gitlib.validate_remote_url(url, HOSTS)


def test_remote_url_accepted_and_normalised():
    ref = gitlib.validate_remote_url("https://GitHub.com/acme/demo.git", HOSTS)
    assert (ref.host, ref.path, ref.clone_url) == ("github.com", "acme/demo", "https://github.com/acme/demo.git")
    assert gitlib.validate_remote_url("https://gitlab.com/g/sub/proj", HOSTS).path == "g/sub/proj"


@pytest.mark.parametrize("name", ["", "-x", "a..b", "a//b", "a/", "a.lock", "a b", "a@{b", "x" * 200, "--upload-pack=x"])
def test_branch_names_rejected(name):
    with pytest.raises(gitlib.GitError):
        gitlib.validate_branch_name(name)


def test_token_is_scrubbed_from_git_errors():
    assert "SECRETTOKEN" not in gitlib._scrub("fatal: bad SECRETTOKEN here\nAuthorization: Basic abc", ("github", "SECRETTOKEN"))


# --- real git on a local repository --------------------------------------------------------
def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("def f():\n    return 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root, tmp_path / ".home"


async def test_git_diff_commit_rollback_and_hooks_disabled(repo, tmp_path):
    root, home = repo
    base = _git(root, "rev-parse", "HEAD").strip()
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\ntouch /tmp/HOOK_RAN_SHOULD_NOT_EXIST\nexit 1\n")
    hook.chmod(0o755)
    wt = tmp_path / "wt"
    git = gitlib.Git(root, home)
    await gitlib.worktree_add(git, wt, "ai/test-1", base)
    wgit = gitlib.Git(wt, home)
    (wt / "a.py").write_text("def f():\n    return 2\n")
    (wt / "new.py").write_text("x = 1\n")
    files = dict((p, s) for s, p in await wgit.changed_files(base))
    assert files == {"a.py": "M", "new.py": "A"}
    assert "+    return 2" in await wgit.diff(base)
    assert await wgit.numstat(base) == [(1, 1, "a.py"), (1, 0, "new.py")]
    commit = await wgit.commit("change", "Bot", "bot@x.invalid")  # a failing hook would raise
    assert not os.path.exists("/tmp/HOOK_RAN_SHOULD_NOT_EXIST")
    assert commit != base and not await wgit.is_dirty()
    (wt / "a.py").write_text("junk\n")
    assert await wgit.is_dirty()
    await wgit.reset_hard(commit)
    await wgit.clean()
    assert (wt / "a.py").read_text().endswith("return 2\n") and not await wgit.is_dirty()
    assert await wgit.is_ancestor(base, commit) and not await wgit.is_ancestor(commit, base)
    assert [c["subject"] for c in await wgit.log(base)] == ["change"]
    with pytest.raises(gitlib.GitError):
        await wgit.reset_hard("not-a-sha")


async def test_merge_conflict_detection(repo, tmp_path):
    root, home = repo
    base = _git(root, "rev-parse", "HEAD").strip()
    git = gitlib.Git(root, home)
    wt = tmp_path / "wt"
    await gitlib.worktree_add(git, wt, "ai/c-1", base)
    (root / "a.py").write_text("def f():\n    return 'upstream'\n")
    _git(root, "commit", "-qam", "upstream")
    upstream = _git(root, "rev-parse", "HEAD").strip()
    (wt / "a.py").write_text("def f():\n    return 'mine'\n")
    wgit = gitlib.Git(wt, home)
    await wgit.commit("mine", "Bot", "b@x.invalid")
    assert await wgit.merge_conflicts(upstream) == ["a.py"]
    assert await wgit.merge_conflicts(base) == []


# --- parsing --------------------------------------------------------------------------------
def test_python_parsing_symbols_imports_refs():
    p = parse_python("import os\nfrom .util import helper\n\nclass A:\n    def m(self):\n        return helper(1)\n\nasync def f(x: int) -> int:\n    return A().m()\n")
    assert [(s.qualname, s.kind) for s in p.symbols] == [("A", "class"), ("A.m", "method"), ("f", "function")]
    assert [(i.module, i.names) for i in p.imports] == [("os", []), (".util", ["helper"])]
    assert ("helper", "A.m") in [(r.name, r.container) for r in p.refs]
    assert parse_python("def broken(:\n").syntax_error


def test_javascript_parsing_and_import_resolution():
    p = parse_javascript("import x from './x'\nconst y = require('./y')\nexport class A {\n  run(a) {\n    helper(a)\n  }\n}\nexport const f = (a) => a\n")
    assert {s.qualname for s in p.symbols} == {"A", "A.run", "f"}
    assert [i.module for i in p.imports] == ["./x", "./y"]
    assert "helper" in [r.name for r in p.refs]
    known = {"src/x.ts", "src/lib/index.js", "pkg/mod.py", "pkg/__init__.py", "pkg/sub/z.py"}
    assert resolve_import("javascript", "src/a.ts", Import("./x", [], 1), known) == "src/x.ts"
    assert resolve_import("javascript", "src/a.ts", Import("./lib", [], 1), known) == "src/lib/index.js"
    assert resolve_import("javascript", "src/a.ts", Import("react", [], 1), known) is None
    assert resolve_import("python", "pkg/a.py", Import(".mod", [], 1), known) == "pkg/mod.py"
    assert resolve_import("python", "pkg/a.py", Import(".", ["sub"], 1), known) == "pkg/__init__.py"
    assert resolve_import("python", "pkg/a.py", Import("pkg.sub.z", [], 1), known) == "pkg/sub/z.py"


def test_chunking_overlaps_and_covers():
    text = "\n".join(f"line {i}" for i in range(1, 101))
    chunks = chunk_lines(text, window=40, overlap=8)
    assert chunks[0][:2] == (1, 40) and chunks[1][0] == 33 and chunks[-1][1] == 100


# --- static review ---------------------------------------------------------------------------
DIFF = """diff --git a/app/x.py b/app/x.py
new file mode 100644
--- /dev/null
+++ b/app/x.py
@@ -0,0 +1,4 @@
+import os, subprocess
+os.system("ls")
+subprocess.run("x", shell=True)
+token = "ghp_abcdefghijklmnopqrstuvwxyz0123"
diff --git a/tests/test_a.py b/tests/test_a.py
deleted file mode 100644
--- a/tests/test_a.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def test(): pass
-x
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1 +1 @@
+name: ci
"""


def test_static_review_findings_and_verdict():
    findings = analyze_change(parse_diff(DIFF), {"app/x.py": "def broken(:\n"})
    rules = {f.rule for f in findings}
    assert {"secret.github_token", "code.os_system", "code.shell_true", "tests.deleted", "path.sensitive", "python.syntax"} <= rules
    assert findings[0].severity == "critical"
    assert verdict_for([f.as_dict() for f in findings]) == "blocked"
    clean = analyze_change(parse_diff("diff --git a/doc.md b/doc.md\n--- a/doc.md\n+++ b/doc.md\n@@ -1 +1 @@\n+hello\n"))
    assert verdict_for([f.as_dict() for f in clean]) == "clean"
    placeholder = analyze_change(parse_diff('diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+password = "your_password_here_example"\n'))
    assert not [f for f in placeholder if f.category == "security"]


# --- run profiles -----------------------------------------------------------------------------
def test_run_profiles_are_closed_and_safe():
    spec = build_run_spec("python_unittest", {"path": "tests", "pattern": "test_*.py"})
    assert spec.runtime == "python" and "unittest" in spec.command and "/workspace/src" in spec.command
    for bad in ({"path": "../x"}, {"path": "/etc"}, {"pattern": "x; import os"}, {"path": ".git/x"}):
        with pytest.raises(RunProfileError):
            build_run_spec("python_unittest", bad)
    with pytest.raises(RunProfileError):
        build_run_spec("bash", {})
    with pytest.raises(RunProfileError):
        build_run_spec("python_script", {})
    # Injection attempt travels as data (JSON), never as code.
    spec = build_run_spec("python_script", {"path": "a.py", "args": ["'; import os; os.system('x') #"]})
    compile(spec.command, "<spec>", "exec")
    assert "json.loads(" in spec.command
    node = build_run_spec("node_script", {"path": "a.js", "args": ["`${process.exit()}`"]})
    assert node.runtime == "node" and "JSON.parse" in node.command


def test_generated_python_runner_really_runs_unittest(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(1, 1)\n")
    spec = build_run_spec("python_unittest", {"path": "tests"}).command.replace("/workspace/src", str(tmp_path))
    ok = subprocess.run(["python3", "-c", spec], capture_output=True, text=True)
    assert ok.returncode == 0 and "OK" in ok.stderr + ok.stdout
    (tmp_path / "tests" / "test_ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(1, 2)\n")
    assert subprocess.run(["python3", "-c", spec], capture_output=True, text=True).returncode == 1
    (tmp_path / "tests" / "test_ok.py").write_text("x = 1\n")  # zero tests must not count as success
    assert subprocess.run(["python3", "-c", spec], capture_output=True, text=True).returncode == 1


# --- crypto & planner ---------------------------------------------------------------------------
def test_token_encryption_roundtrip_and_isolation(monkeypatch):
    settings = get_settings()
    token = "ghp_exampletoken1234567890"
    blob = encrypt_token(settings, token)
    assert token not in blob and decrypt_token(settings, blob) == token and token_hint(token) == "…7890"
    monkeypatch.setattr(settings, "app_secret_key", settings.app_secret_key + "-rotated")
    with pytest.raises(TokenCryptoError):
        decrypt_token(settings, blob)


def test_planner_shapes_per_kind():
    change = plan_coding_task("change", "arch {x}", 1).definition["steps"]
    assert [(s["id"], s["agent_id"]) for s in change] == [
        ("analyze", "code_architect_agent"), ("implement", "code_engineer_agent"), ("verify", "code_tester_agent")]
    assert "{x}" not in change[0]["prompt"]  # braces neutralised
    explain = plan_coding_task("explain", "", 1).definition["steps"]
    assert [s["id"] for s in explain] == ["analyze"]
    from app.agents.registry import get_agent_by_id

    assert "code_write_file" not in get_agent_by_id("code_architect_agent").allowed_tool_ids
    assert "code_write_file" in get_agent_by_id("code_engineer_agent").allowed_tool_ids
    for agent in ("code_architect_agent", "code_engineer_agent", "code_tester_agent"):
        assert not {t for t in get_agent_by_id(agent).allowed_tool_ids if "publish" in t or "push" in t or "commit" in t}


# --- resource-abuse regressions --------------------------------------------------------------------
async def test_grep_treats_the_search_text_literally_and_cannot_backtrack(tmp_path):
    import time

    from app.services.code_workspace_service import CodeWorkspaceService

    (tmp_path / "a.py").write_text("x = 'a' * 10\nprint('(a+)+$')\n" + "a" * 5000 + "!\n")
    service = CodeWorkspaceService(None, get_settings())  # type: ignore[arg-type]
    started = time.monotonic()
    hits = await service.grep(tmp_path, "(a+)+$")  # a catastrophic regex if it were compiled as one
    assert time.monotonic() - started < 2
    assert [(p, n) for p, n, _ in hits] == [("a.py", 2)]  # found as literal text
    assert [n for _, n, _ in await service.grep(tmp_path, "PRINT")] == [2]  # case-insensitive


def test_long_lines_are_bounded_in_static_review_and_parsing():
    import time

    long_line = "+" + "execute(f'" + "select " * 40_000 + "'"
    diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -0,0 +1 @@\n" + long_line + "\n"
    started = time.monotonic()
    analyze_change(parse_diff(diff))
    parse_javascript("const f = (" + "a," * 200_000 + ") => 1\n")
    assert time.monotonic() - started < 3
