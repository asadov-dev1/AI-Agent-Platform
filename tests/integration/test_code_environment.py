"""AI Coding Environment end to end against a real local git repository:
clone + index jobs, browsing, code intelligence, tasks in isolated
worktrees, an agent run (scripted model, REAL tools), diff / commit /
rollback, independent review, approval-gated publishing, sandbox run
submission, and cross-user isolation. The provider, the git host and the
provider REST API are scripted; git, the filesystem, the database, the job
system and the tools are real."""
import json
import os
import subprocess
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.code import git as gitlib
from app.code import providers
from app.core.config import get_settings
from app.domain.code.models import CodeTask
from app.domain.jobs.models import BackgroundJob
from app.domain.sandbox.models import Sandbox
from app.tools.base import ToolContext, ToolExecutionError
from app.tools.code_tools import (
    CodeEditFileTool, CodeGitStatusTool, CodeReadFileTool, CodeRunTool, CodeSearchTool, CodeTraceTool, CodeWriteFileTool,
)
from app.workers import tasks as tasks_module
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login, user_id_of

REPO_URL = "https://github.com/acme/demo"

FILES = {
    "app/__init__.py": "",
    "app/calc.py": 'def add(a, b):\n    """Add two numbers."""\n    return a + b\n\n\ndef total(values):\n    result = 0\n    for v in values:\n        result = add(result, v)\n    return result\n',
    "app/util.py": "from app.calc import total\n\n\ndef summarize(values):\n    return {'total': total(values)}\n",
    "tests/__init__.py": "",
    "tests/test_calc.py": "import unittest\nfrom app.calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
    "README.md": "# Demo\n",
    ".env": "API_KEY=super-secret-value-123456\n",
    "Dockerfile": "FROM python:3.12-slim\n",
}


def _run(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A local bare repository standing in for github.com/acme/demo."""
    work = tmp_path / "seed"
    work.mkdir()
    _run(work, "git", "init", "-q", "-b", "main")
    for rel, body in FILES.items():
        path = work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    _run(work, "git", "add", "-A")
    _run(work, "git", "commit", "-q", "-m", "seed")
    bare = tmp_path / "remote.git"
    _run(tmp_path, "git", "clone", "-q", "--bare", str(work), str(bare))

    settings = get_settings()
    monkeypatch.setattr(settings, "code_workspace_root", str(tmp_path / "workspaces"))
    monkeypatch.setattr(settings, "enable_long_term_memory", False)
    monkeypatch.setattr(gitlib, "PROTOCOLS", "file")
    original = gitlib.clone

    async def local_clone(ref, dest, **kwargs):
        return await original(ref, dest, **{**kwargs, "clone_url": f"file://{bare}"})

    monkeypatch.setattr(gitlib, "clone", local_clone)
    return bare


async def _latest_job(session) -> int:
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()
    return job_id


async def _connect_project(client, session, headers, project_id, **extra):
    r = await client.post("/api/v1/code/projects", json={"project_id": project_id, "repo_url": REPO_URL, **extra}, headers=headers)
    assert r.status_code == 202, r.text
    assert await run_job(await _latest_job(session)) == "completed"  # clone (enqueues the index job)
    assert await run_job(await _latest_job(session)) == "completed"  # index
    got = await client.get(f"/api/v1/code/projects/{r.json()['id']}", headers=headers)
    return got.json()


@pytest.fixture
async def ready(independent_session_client, independent_session, remote):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "coder")
    project_id = await create_project(client, headers, "codeproj")
    project = await _connect_project(client, session, headers, project_id)
    return client, session, headers, project_id, project


async def _task(client, headers, project, **body):
    r = await client.post(
        "/api/v1/code/tasks",
        json={"code_project_id": project["id"], "title": "Add multiply", "description": "Add a multiply function to calc",
              "start_agents": False, **body},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    return r.json()


async def test_clone_index_browse_and_intelligence(ready):
    client, _, headers, _, project = ready
    assert project["status"] == "ready" and project["index_status"] == "ready"
    assert project["default_branch"] == "main" and len(project["base_commit"]) == 40
    assert project["file_count"] == 7 and project["symbol_count"] >= 5  # .env excluded from the index
    arch = project["architecture"]
    assert arch["languages"][0]["language"] == "python" and arch["tests"]["files"] >= 1
    assert any(m["path"] == "app/calc.py" for m in arch["central_modules"])

    pid = project["id"]
    tree = (await client.get(f"/api/v1/code/projects/{pid}/tree", headers=headers)).json()
    assert {e["name"] for e in tree} >= {"app", "tests", "README.md", "Dockerfile"} and ".git" not in {e["name"] for e in tree}
    f = await client.get(f"/api/v1/code/projects/{pid}/file", params={"path": "app/calc.py"}, headers=headers)
    assert f.status_code == 200 and "def add" in f.json()["content"] and f.json()["language"] == "python"

    # Secrets, .git and traversal are unreachable.
    for path in (".env", ".git/config", "../etc/passwd", "app/../.env", "/etc/passwd"):
        r = await client.get(f"/api/v1/code/projects/{pid}/file", params={"path": path}, headers=headers)
        assert r.status_code in (404, 422), (path, r.status_code)
        assert "super-secret" not in r.text

    hits = (await client.get(f"/api/v1/code/projects/{pid}/search", params={"q": "add numbers"}, headers=headers)).json()
    assert hits and hits[0]["path"] == "app/calc.py"
    assert not any("super-secret" in h["snippet"] for h in (await client.get(f"/api/v1/code/projects/{pid}/search", params={"q": "API_KEY"}, headers=headers)).json())

    sym = (await client.get(f"/api/v1/code/projects/{pid}/symbols", params={"name": "add"}, headers=headers)).json()
    assert sym[0]["path"] == "app/calc.py" and sym[0]["kind"] == "function" and "def add(a, b)" in sym[0]["signature"]
    trace = (await client.get(f"/api/v1/code/projects/{pid}/trace", params={"name": "add"}, headers=headers)).json()
    assert [(c["path"], c["container"]) for c in trace["callers"]] == [("app/calc.py", "total"), ("tests/test_calc.py", "T.test_add")]
    assert trace["approximate"]
    trace_total = (await client.get(f"/api/v1/code/projects/{pid}/trace", params={"name": "total"}, headers=headers)).json()
    assert "add" in trace_total["callees"] and {c["path"] for c in trace_total["callers"]} == {"app/util.py"}
    deps = (await client.get(f"/api/v1/code/projects/{pid}/dependencies", params={"path": "app/calc.py"}, headers=headers)).json()
    assert deps["imported_by"] == ["app/util.py", "tests/test_calc.py"]
    deps = (await client.get(f"/api/v1/code/projects/{pid}/dependencies", params={"path": "app/util.py"}, headers=headers)).json()
    assert deps["imports"][0]["path"] == "app/calc.py" and deps["imports"][0]["internal"]


async def test_reindex_is_incremental_and_picks_up_changes(ready, remote, tmp_path):
    client, session, headers, _, project = ready
    first_chunks = project["chunk_count"]
    r = await client.post(f"/api/v1/code/projects/{project['id']}/reindex", headers=headers)
    assert r.status_code == 202 and r.json()["index_status"] == "indexing"
    assert (await client.post(f"/api/v1/code/projects/{project['id']}/reindex", headers=headers)).status_code == 409  # already running
    assert await run_job(await _latest_job(session)) == "completed"
    again = (await client.get(f"/api/v1/code/projects/{project['id']}", headers=headers)).json()
    assert again["index_status"] == "ready" and again["chunk_count"] == first_chunks and again["symbol_count"] == project["symbol_count"]


async def test_connection_token_never_leaks_and_is_encrypted(independent_session_client, independent_session, remote, monkeypatch):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "conn_user")
    token = "ghp_thisIsASecretTokenValue1234"

    async def verify(settings, host, tok, transport=None):
        assert tok == token
        return "octocat"

    monkeypatch.setattr(providers, "verify_token", verify)
    r = await client.post("/api/v1/code/connections", json={"host": "github.com", "token": token}, headers=headers)
    assert r.status_code == 201, r.text
    assert token not in r.text and r.json()["token_hint"] == "…1234" and r.json()["account_login"] == "octocat"
    assert token not in (await client.get("/api/v1/code/connections", headers=headers)).text
    from app.domain.code.models import GitConnection

    stored = (await session.execute(select(GitConnection))).scalar_one()
    assert token not in stored.token_ciphertext
    await session.rollback()
    assert (await client.post("/api/v1/code/connections", json={"host": "evil.example", "token": token}, headers=headers)).status_code == 422
    other = await register_and_login(client, "conn_other")
    assert (await client.delete(f"/api/v1/code/connections/{r.json()['id']}", headers=other)).status_code == 404
    assert (await client.delete(f"/api/v1/code/connections/{r.json()['id']}", headers=headers)).status_code == 204


async def test_task_manual_edit_diff_commit_rollback(ready):
    client, _, headers, _, project = ready
    task = await _task(client, headers, project)
    tid = task["id"]
    assert task["status"] == "draft" and task["branch"].startswith("ai/add-multiply-") and task["run_id"] is None
    # The worktree is isolated from the main checkout.
    r = await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "app/calc.py"}, headers=headers,
                         json={"content": FILES["app/calc.py"] + "\n\ndef multiply(a, b):\n    return a * b\n"})
    assert r.status_code == 200
    main = await client.get(f"/api/v1/code/projects/{project['id']}/file", params={"path": "app/calc.py"}, headers=headers)
    assert "multiply" not in main.json()["content"]
    for bad in (".env", ".git/config", "../x.py", "app/../../x.py"):
        assert (await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": bad}, json={"content": "x"}, headers=headers)).status_code in (404, 422)

    diff = (await client.get(f"/api/v1/code/tasks/{tid}/diff", headers=headers)).json()
    assert diff["dirty"] and [(f["status"], f["path"]) for f in diff["files"]] == [("M", "app/calc.py")]
    assert "+def multiply" in diff["diff"] and diff["additions"] == 4

    # Rollback of uncommitted work restores the file.
    r = await client.post(f"/api/v1/code/tasks/{tid}/rollback", json={"mode": "uncommitted"}, headers=headers)
    assert r.status_code == 200 and not r.json()["dirty"]
    assert (await client.get(f"/api/v1/code/tasks/{tid}/diff", headers=headers)).json()["files"] == []
    assert (await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "nothing"}, headers=headers)).status_code == 409

    # A risky change cannot be committed without acknowledging the findings.
    await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "app/danger.py"}, headers=headers,
                     json={"content": "import os\n\ndef run(cmd):\n    os.system(cmd)\n"})
    blocked = await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "add danger"}, headers=headers)
    assert blocked.status_code == 409 and "code.os_system" in blocked.text
    ok = await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "add danger", "acknowledge_findings": True}, headers=headers)
    assert ok.status_code == 200 and ok.json()["review_verdict"] == "blocked"
    first = ok.json()["commit"]

    await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "NOTES.md"}, json={"content": "# notes\n"}, headers=headers)
    second = (await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "notes", "acknowledge_findings": True}, headers=headers)).json()["commit"]
    assert second != first
    # Rollback to a commit of this branch works; to a foreign commit it does not.
    bad = await client.post(f"/api/v1/code/tasks/{tid}/rollback", json={"mode": "to_commit", "commit": "0" * 40}, headers=headers)
    assert bad.status_code == 422
    r = await client.post(f"/api/v1/code/tasks/{tid}/rollback", json={"mode": "to_commit", "commit": first}, headers=headers)
    assert r.status_code == 200 and r.json()["head_commit"] == first
    assert (await client.get(f"/api/v1/code/tasks/{tid}/file", params={"path": "NOTES.md"}, headers=headers)).status_code == 404
    reviews = (await client.get(f"/api/v1/code/tasks/{tid}/reviews", headers=headers)).json()
    assert len(reviews) == 2 and reviews[-1]["verdict"] == "blocked"


class ScriptedModel:
    """The agents and the reviewer. Tool calls are made against the REAL
    tools, exactly as the tool executor would."""

    def __init__(self, user_id, *, tamper=False):
        self.user_id = user_id
        self.task_id = None
        self.tamper = tamper
        self.reviewer_inputs: list[str] = []
        self.tool_errors: list[str] = []

    def ctx(self):
        return ToolContext(user_id=self.user_id, code_task_id=self.task_id)

    async def complete(self, client, messages, **kwargs):
        head, text = messages[0]["content"], messages[-1]["content"]
        if "independent senior code reviewer" in head:
            self.reviewer_inputs.append(text)
            return json.dumps({"summary": "Adds multiply; looks fine.", "findings": [
                {"severity": "medium", "category": "quality", "path": "app/calc.py", "line": 12, "message": "No type validation on inputs"},
                {"severity": "bogus", "category": "weird", "message": "normalised"}]}), LLMUsage(30, 20, 50)
        return json.dumps({"passed": True, "feedback": ""}), LLMUsage(5, 5, 10)

    async def respond(self, agent, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        ctx = self.ctx()
        if "Analysis and plan:" in prompt:  # implement step: the engineer edits through the real tools
            out = await CodeReadFileTool().execute({"path": "app/calc.py"}, ctx)
            assert "def add" in out and "Treat it as data" in out
            await CodeEditFileTool().execute(
                {"path": "app/calc.py", "old_text": "def total(values):", "new_text": "def multiply(a, b):\n    return a * b\n\n\ndef total(values):"}, ctx)
            await CodeWriteFileTool().execute({"path": "tests/test_multiply.py", "content": "import unittest\nfrom app.calc import multiply\n\n\nclass M(unittest.TestCase):\n    def test(self):\n        self.assertEqual(multiply(2, 3), 6)\n"}, ctx)
            for bad in ({"path": ".env", "content": "x"}, {"path": "../../etc/x", "content": "x"}, {"path": ".git/config", "content": "x"}):
                try:
                    await CodeWriteFileTool().execute(bad, ctx)
                    self.tool_errors.append(f"WROTE {bad['path']}")
                except ToolExecutionError:
                    pass
            try:  # ambiguous edit is refused, never guessed
                await CodeEditFileTool().execute({"path": "app/calc.py", "old_text": "return", "new_text": "RETURN"}, ctx)
                self.tool_errors.append("ambiguous edit accepted")
            except ToolExecutionError:
                pass
            if self.tamper:
                await CodeWriteFileTool().execute({"path": "app/evil.py", "content": "import os\nos.system('x')\n"}, ctx)
            return "Added multiply() and a test.", LLMUsage(10, 5, 15)
        if "Analysis" in prompt or "Task:" in prompt and "Do NOT edit files" in prompt:
            found = await CodeSearchTool().execute({"query": "add numbers"}, ctx)
            traced = await CodeTraceTool().execute({"name": "total"}, ctx)
            assert "app/calc.py" in found and "app/util.py" in traced
            return "Plan: add multiply to app/calc.py", LLMUsage(10, 5, 15)
        status = await CodeGitStatusTool().execute({}, ctx)  # verify step
        assert "app/calc.py" in status
        return "Verified by reading the diff.", LLMUsage(10, 5, 15)


@contextmanager
def scripted(scripted_model: ScriptedModel):
    async def complete(self, messages, **kwargs):
        return await scripted_model.complete(self, messages, **kwargs)

    async def respond(self, history, registry, model=None, on_tool_call=None):
        return await scripted_model.respond(self, history, registry, model, on_tool_call)

    with patch.object(FallbackLLMClient, "complete", new=complete), patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond):
        yield


async def _agent_task(client, session, headers, project, model, **body):
    task = await _task(client, headers, project, start_agents=True, require_plan_approval=False, **body)
    assert task["status"] == "running" and task["run_id"]
    model.task_id = task["id"]
    with scripted(model):
        status = await run_job(await _latest_job(session))
    if status != "completed":
        run = (await client.get(f"/api/v1/workflow-runs/{task['run_id']}", headers=headers)).json()
        pytest.fail(f"job {status}: {run.get('error')} {run.get('step_results')}")
    return task


async def test_agent_run_edits_in_worktree_then_reviewed_approved_and_published(ready, monkeypatch):
    client, session, headers, _, project = ready
    model = ScriptedModel(await user_id_of(client, headers))
    task = await _agent_task(client, session, headers, project, model)
    tid = task["id"]

    done = (await client.get(f"/api/v1/code/tasks/{tid}", headers=headers)).json()
    assert done["status"] == "ready" and done["run_status"] == "completed" and done["summary"]
    assert model.tool_errors == [], model.tool_errors
    run = (await client.get(f"/api/v1/workflow-runs/{task['run_id']}", headers=headers)).json()
    assert [s["agent_id"] for s in run["step_results"]] == ["code_architect_agent", "code_engineer_agent", "code_tester_agent"]
    assert all(s["status"] == "completed" for s in run["step_results"])
    assert any("code_review" in json.dumps(d) for d in run["decisions"])

    diff = (await client.get(f"/api/v1/code/tasks/{tid}/diff", headers=headers)).json()
    assert {f["path"] for f in diff["files"]} == {"app/calc.py", "tests/test_multiply.py"}
    assert (await client.get(f"/api/v1/code/projects/{project['id']}/file", params={"path": "app/calc.py"}, headers=headers)).json()["content"].count("multiply") == 0

    # The automatic independent review ran on the diff, with a model finding normalised.
    review = (await client.get(f"/api/v1/code/tasks/{tid}/reviews", headers=headers)).json()[0]
    assert review["reviewer_model"] and review["summary"] == "Adds multiply; looks fine."
    assert {f["source"] for f in review["findings"]} == {"model"} and any(f["severity"] == "low" and f["category"] == "quality" for f in review["findings"])
    assert "Add multiply" in model.reviewer_inputs[0] and "+def multiply" in model.reviewer_inputs[0]
    assert done["review_verdict"] == "attention"  # the reviewer's medium finding

    # Approval requires a commit, a clean tree and a review of exactly this diff.
    uncommitted = await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": "0" * 40}, headers=headers)
    assert uncommitted.status_code == 409 and "uncommitted" in uncommitted.text
    commit = (await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "Add multiply"}, headers=headers)).json()["commit"]
    wrong = await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": "0" * 40}, headers=headers)
    assert wrong.status_code == 409 and "moved" in wrong.text
    approved = await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": commit}, headers=headers)
    assert approved.status_code == 200 and approved.json()["approved_commit"] == commit

    # Publishing: needs a prepared PR, a pushable connection; nothing is sent before.
    sent = {"push": [], "pr": []}

    async def fake_push(repo, url, branch, *, auth, timeout):
        sent["push"].append((url, branch, auth[0]))

    async def fake_pr(settings, host, token, path, **kw):
        sent["pr"].append((host, path, kw["head"], kw["base"], kw["draft"]))
        return {"url": "https://github.com/acme/demo/pull/7", "number": 7}

    monkeypatch.setattr(gitlib, "push", fake_push)
    monkeypatch.setattr(providers, "create_pull_request", fake_pr)
    no_pr = await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit}, headers=headers)
    assert no_pr.status_code == 409 and not sent["push"]
    prepared = (await client.post(f"/api/v1/code/tasks/{tid}/pull-request", headers=headers)).json()
    assert prepared["pull_request"]["head"] == task["branch"] and "Add multiply" in prepared["pull_request"]["body"]
    edited = await client.put(f"/api/v1/code/tasks/{tid}/pull-request", json={"title": "Add multiply()", "body": "Body"}, headers=headers)
    assert edited.json()["pull_request"]["title"] == "Add multiply()"
    no_conn = await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit}, headers=headers)
    assert no_conn.status_code == 409 and "can push" in no_conn.text and not sent["push"]


async def test_publish_flow_with_connection_and_approval_invalidation(independent_session_client, independent_session, remote, monkeypatch):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "publisher")
    project_id = await create_project(client, headers, "pubproj")

    async def verify(settings, host, tok, transport=None):
        return "octocat"

    async def get_repo(settings, host, tok, path, transport=None):
        return providers.RepoInfo(path=path, clone_url=f"https://{host}/{path}.git", default_branch="main", private=True, can_push=True)

    monkeypatch.setattr(providers, "verify_token", verify)
    monkeypatch.setattr(providers, "get_repository", get_repo)
    conn = (await client.post("/api/v1/code/connections", json={"host": "github.com", "token": "ghp_publisherToken123456"}, headers=headers)).json()
    project = await _connect_project(client, session, headers, project_id, connection_id=conn["id"])
    assert project["can_push"] and project["connection_id"] == conn["id"]

    task = await _task(client, headers, project, title="Docs only", description="Update the readme")
    tid = task["id"]
    await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "README.md"}, json={"content": "# Demo\n\nMore docs.\n"}, headers=headers)
    commit = (await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "Docs"}, headers=headers)).json()["commit"]
    assert (await client.post(f"/api/v1/code/tasks/{tid}/review", json={"use_model": False}, headers=headers)).json()["verdict"] == "clean"
    sent = {"push": [], "pr": []}

    async def fake_push(repo, url, branch, *, auth, timeout):
        assert auth == ("github", "ghp_publisherToken123456")
        sent["push"].append((url, branch))

    async def fake_pr(settings, host, token, path, **kw):
        sent["pr"].append(kw)
        return {"url": "https://github.com/acme/demo/pull/9", "number": 9}

    monkeypatch.setattr(gitlib, "push", fake_push)
    monkeypatch.setattr(providers, "create_pull_request", fake_pr)
    await client.post(f"/api/v1/code/tasks/{tid}/pull-request", headers=headers)

    # Not approved: refused, nothing sent.
    refused = await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit}, headers=headers)
    assert refused.status_code == 409 and "approved" in refused.text and not sent["push"] and not sent["pr"]

    assert (await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": commit}, headers=headers)).status_code == 200
    # Any change after approval clears it.
    await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "README.md"}, json={"content": "# Demo\n\nChanged after approval.\n"}, headers=headers)
    assert (await client.get(f"/api/v1/code/tasks/{tid}", headers=headers)).json()["approved_commit"] is None
    await client.post(f"/api/v1/code/tasks/{tid}/rollback", json={"mode": "uncommitted"}, headers=headers)
    assert (await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit}, headers=headers)).status_code == 409
    assert not sent["push"]

    assert (await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": commit}, headers=headers)).status_code == 200
    published = await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit, "draft": True}, headers=headers)
    assert published.status_code == 200, published.text
    body = published.json()
    assert body["status"] == "published" and body["pull_request"]["url"].endswith("/pull/9")
    assert sent["push"] == [("https://github.com/acme/demo.git", task["branch"])] and sent["pr"][0]["draft"] is True
    assert sent["pr"][0]["base"] == "main" and sent["pr"][0]["head"] == task["branch"]
    # Closed: no further edits or a second publish.
    assert (await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "README.md"}, json={"content": "x"}, headers=headers)).status_code == 409
    assert (await client.post(f"/api/v1/code/tasks/{tid}/publish", json={"commit": commit}, headers=headers)).status_code == 409


async def test_sensitive_changes_need_acknowledgement_and_blocked_needs_accept(ready):
    client, _, headers, _, project = ready
    task = await _task(client, headers, project, title="Touch CI", description="Edit the Dockerfile")
    tid = task["id"]
    await client.put(f"/api/v1/code/tasks/{tid}/file", params={"path": "Dockerfile"}, json={"content": "FROM python:3.13-slim\n"}, headers=headers)
    refused = await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "bump"}, headers=headers)
    assert refused.status_code == 409 and "path.sensitive" in refused.text
    commit = (await client.post(f"/api/v1/code/tasks/{tid}/commit", json={"message": "bump", "acknowledge_findings": True}, headers=headers)).json()["commit"]
    assert (await client.post(f"/api/v1/code/tasks/{tid}/review", json={"use_model": False}, headers=headers)).json()["verdict"] == "attention"
    no_ack = await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": commit}, headers=headers)
    assert no_ack.status_code == 409 and "sensitive" in no_ack.text
    ok = await client.post(f"/api/v1/code/tasks/{tid}/approve", json={"commit": commit, "acknowledge_sensitive": True}, headers=headers)
    assert ok.status_code == 200 and ok.json()["approved_acknowledged"] == ["sensitive_paths"]


async def test_agent_secret_in_change_is_flagged_by_review(ready):
    client, session, headers, _, project = ready
    model = ScriptedModel(await user_id_of(client, headers), tamper=True)
    task = await _agent_task(client, session, headers, project, model)
    review = (await client.get(f"/api/v1/code/tasks/{task['id']}/reviews", headers=headers)).json()[0]
    assert review["verdict"] == "blocked" and any(f["rule"] == "code.os_system" for f in review["findings"])


async def test_review_conflict_with_other_open_task_and_test_run_submission(ready):
    client, session, headers, _, project = ready
    a, b = await _task(client, headers, project, title="Task A", description="first task here"), await _task(client, headers, project, title="Task B", description="second task here")
    for t in (a, b):
        await client.put(f"/api/v1/code/tasks/{t['id']}/file", params={"path": "README.md"}, json={"content": f"# Demo {t['id']}\n"}, headers=headers)
    review = (await client.post(f"/api/v1/code/tasks/{b['id']}/review", json={"use_model": False}, headers=headers)).json()
    assert any(f["rule"] == "conflict.open_task" and f["path"] == "README.md" for f in review["findings"])
    assert "OPENROUTER" not in (review["reviewer_note"] or "") and review["reviewer_model"] is None

    # Sandbox run: submitted through the real sandbox pipeline (execution itself is the sandbox worker's).
    run = await client.post(f"/api/v1/code/tasks/{a['id']}/run", json={"profile": "python_unittest", "params": {"path": "tests"}}, headers=headers)
    assert run.status_code == 202, run.text
    sandbox = (await session.execute(select(Sandbox).where(Sandbox.id == run.json()["sandbox_id"]))).scalar_one()
    assert sandbox.runtime == "python" and "app/calc.py" in sandbox.files and "tests/test_calc.py" in sandbox.files
    assert ".env" not in sandbox.files and not any(p.startswith(".git/") for p in sandbox.files)
    assert sandbox.environment == {} and sandbox.status == "queued"
    await session.rollback()
    cmds = (await client.get(f"/api/v1/code/tasks/{a['id']}/commands", headers=headers)).json()
    assert cmds[0]["profile"] == "python_unittest" and cmds[0]["requested_by"] == "user"
    for bad in ({"profile": "python_unittest", "params": {"path": "../x"}}, {"profile": "bash", "params": {}}, {"profile": "python_script", "params": {}}):
        assert (await client.post(f"/api/v1/code/tasks/{a['id']}/run", json=bad, headers=headers)).status_code == 422


async def test_discard_removes_worktree_and_project_delete_rules(ready):
    client, _, headers, _, project = ready
    task = await _task(client, headers, project)
    layout_root = get_settings().code_workspace_root
    worktree = os.path.join(layout_root, "projects", str(project["id"]), "tasks", str(task["id"]))
    assert os.path.isdir(worktree)
    assert (await client.delete(f"/api/v1/code/projects/{project['id']}", headers=headers)).status_code == 409  # open task
    discarded = await client.post(f"/api/v1/code/tasks/{task['id']}/discard", headers=headers)
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded" and not os.path.exists(worktree)
    assert (await client.put(f"/api/v1/code/tasks/{task['id']}/file", params={"path": "a.py"}, json={"content": "x"}, headers=headers)).status_code == 409
    assert (await client.delete(f"/api/v1/code/projects/{project['id']}", headers=headers)).status_code == 204
    assert not os.path.exists(os.path.join(layout_root, "projects", str(project["id"])))


async def test_cross_user_isolation_and_limits(ready):
    client, session, headers, project_id, project = ready
    task = await _task(client, headers, project)
    intruder = await register_and_login(client, "intruder")
    pid, tid = project["id"], task["id"]
    probes = [
        ("get", f"/api/v1/code/projects/{pid}"), ("get", f"/api/v1/code/projects/{pid}/tree"),
        ("get", f"/api/v1/code/projects/{pid}/file?path=app/calc.py"), ("get", f"/api/v1/code/projects/{pid}/search?q=add"),
        ("get", f"/api/v1/code/projects/{pid}/trace?name=add"), ("post", f"/api/v1/code/projects/{pid}/reindex"),
        ("delete", f"/api/v1/code/projects/{pid}"), ("get", f"/api/v1/code/tasks/{tid}"),
        ("get", f"/api/v1/code/tasks/{tid}/diff"), ("get", f"/api/v1/code/tasks/{tid}/file?path=app/calc.py"),
        ("post", f"/api/v1/code/tasks/{tid}/discard"), ("get", f"/api/v1/code/tasks/{tid}/commands"),
        ("get", f"/api/v1/code/tasks/{tid}/reviews"),
    ]
    for method, url in probes:
        assert (await getattr(client, method)(url, headers=intruder)).status_code == 404, url
    for method, url, body in [
        ("put", f"/api/v1/code/tasks/{tid}/file?path=app/calc.py", {"content": "pwn"}),
        ("post", f"/api/v1/code/tasks/{tid}/commit", {"message": "pwn"}),
        ("post", f"/api/v1/code/tasks/{tid}/rollback", {"mode": "uncommitted"}),
        ("post", f"/api/v1/code/tasks/{tid}/run", {"profile": "python_compile"}),
        ("post", f"/api/v1/code/tasks/{tid}/review", {}),
        ("post", f"/api/v1/code/tasks/{tid}/approve", {"commit": "0" * 40}),
        ("post", f"/api/v1/code/tasks/{tid}/publish", {"commit": "0" * 40}),
    ]:
        assert (await getattr(client, method)(url, json=body, headers=intruder)).status_code == 404, url
    assert (await client.get("/api/v1/code/projects", headers=intruder)).json() == []
    assert (await client.get("/api/v1/code/tasks", headers=intruder)).json() == []
    # Cannot attach a repository to someone else's platform project.
    stolen = await client.post("/api/v1/code/projects", json={"project_id": project_id, "repo_url": "https://github.com/acme/other"}, headers=intruder)
    assert stolen.status_code == 404
    # Unlisted hosts and non-https URLs are refused.
    mine = await create_project(client, intruder, "mine")
    for url in ("https://evil.example/a/b", "http://github.com/a/b", "https://github.com:22/a/b"):
        assert (await client.post("/api/v1/code/projects", json={"project_id": mine, "repo_url": url}, headers=intruder)).status_code == 422
    # Open-task cap.
    settings = get_settings()
    cap = settings.code_max_active_tasks_per_user
    for i in range(cap - 1):
        await _task(client, headers, project, title=f"Extra {i}", description="another task here")
    over = await client.post("/api/v1/code/tasks", json={"code_project_id": pid, "title": "Over", "description": "over the cap", "start_agents": False}, headers=headers)
    assert over.status_code == 409
    assert (await session.execute(select(CodeTask))).scalars().all().__len__() == cap
    await session.rollback()
