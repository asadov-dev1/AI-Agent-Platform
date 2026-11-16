"""Browser security policy: URL validation, domain rules, sensitivity
classification, step planning, and the executor's dynamic approval."""
import pytest

from app.browser import policy
from app.browser.planner import PlanError, plan_steps
from app.tools.base import Tool, ToolContext, ToolRiskLevel
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry


@pytest.mark.parametrize("url", [
    "http://example.com/", "https://user:pw@example.com/", "https://example.com:8443/", "https://localhost/",
    "https://127.0.0.1/", "https://10.0.0.5/", "https://169.254.169.254/latest", "https://[::1]/",
    "https://intranet/", "https://printer.local/", "ftp://example.com/", "javascript:alert(1)", "file:///etc/passwd",
    "https://example.com/\x00", "", "https://" + "a" * 2100 + ".com",
])
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(policy.BrowserPolicyError):
        policy.validate_url(url)


def test_valid_url_and_domain_rules():
    assert policy.validate_url("https://www.example.com/a?b=1") == "https://www.example.com/a?b=1"
    assert policy.validate_url("http://example.com/", allow_http=True)
    with pytest.raises(policy.BrowserPolicyError):
        policy.validate_url("https://evil.com/", allowed=["example.com"])
    with pytest.raises(policy.BrowserPolicyError):  # suffix tricks do not match
        policy.validate_url("https://notexample.com/", allowed=["example.com"])
    policy.validate_url("https://sub.example.com/", allowed=["example.com"])
    with pytest.raises(policy.BrowserPolicyError):
        policy.validate_url("https://sub.bad.com/", blocked=["bad.com"])


def test_effective_allowed_narrows_and_fails_closed():
    assert policy.effective_allowed([], ["a.com"]) == ["a.com"]
    assert policy.effective_allowed(["a.com"], []) == ["a.com"]
    assert policy.effective_allowed(["a.com"], ["x.a.com"]) == ["x.a.com"]
    closed = policy.effective_allowed(["a.com"], ["b.com"])
    with pytest.raises(policy.BrowserPolicyError):
        policy.validate_url("https://b.com/", allowed=closed)
    with pytest.raises(policy.BrowserPolicyError):
        policy.validate_url("https://a.com/", allowed=closed)


def _el(ref, **kw):
    return {"ref": ref, "tag": "button", "type": "", "text": "", "name": "", "href": "", **kw}


def test_sensitivity_classification():
    assert policy.classify_click(_el("e1", text="Place order")) == "purchase"
    assert policy.classify_click(_el("e1", text="Delete my account")) == "account_change"
    assert policy.classify_click(_el("e1", text="Send message")) == "external_communication"
    assert policy.classify_click(_el("e1", text="Go", is_submit=True, in_form=True, form_method="post")) == "submission"
    assert policy.classify_click(_el("e1", text="Search", is_submit=True, in_form=True, form_method="get")) is None
    assert policy.classify_click(_el("e1", tag="a", text="Read more", href="https://x.com/a")) is None
    assert policy.is_credential_field({"type": "password"})
    assert policy.is_credential_field({"type": "text", "autocomplete": "cc-number"})
    assert policy.blocked_link("mailto:a@b.c") and policy.blocked_link("javascript:x") and not policy.blocked_link("https://x.com")


ELEMENTS = [
    _el("e0-a", tag="input", type="text", name="q", in_form=True, form_method="get"),
    _el("e1-b", tag="input", type="password", name="pw", in_form=True, form_method="post"),
    _el("e2-c", text="Buy now"),
    _el("e3-d", tag="a", text="Docs", href="https://x.com/d"),
    _el("e4-e", tag="a", text="Mail us", href="mailto:a@b.c"),
]


def _plan(steps, *, agent=True, has_page=True):
    return plan_steps(steps, ELEMENTS, agent=agent, has_page=has_page, allowed=[], blocked=[])


def test_plan_classifies_and_redacts():
    plan = _plan([{"action": "fill", "ref": "e0-a", "text": "shoes"}, {"action": "click", "ref": "e3-d"}])
    assert not plan.sensitive
    assert _plan([{"action": "click", "ref": "e2-c"}]).categories == ["purchase"]
    # A user may type a password, but it never reaches history.
    user = _plan([{"action": "fill", "ref": "e1-b", "text": "hunter2"}], agent=False)
    assert user.redacted[0]["text"] == "[redacted]" and user.steps[0]["text"] == "hunter2"
    # Enter after a non-GET field submits; after a GET search field it does not.
    assert _plan([{"action": "fill", "ref": "e0-a", "text": "x"}, {"action": "press", "key": "Enter"}]).sensitive is False
    assert _plan([{"action": "press", "key": "Enter"}]).sensitive is True  # unknown focus => assume submit


@pytest.mark.parametrize("steps,agent,has_page", [
    ([{"action": "fill", "ref": "e1-b", "text": "pw"}], True, True),                     # agent + credential field
    ([{"action": "click", "ref": "e4-e"}], True, True),                                  # mailto
    ([{"action": "click", "ref": "e9-z"}], True, True),                                  # unknown ref
    ([{"action": "click", "ref": ["e0-a"]}], True, True),                                # non-string ref
    ([{"action": "click", "ref": "e3-d"}], True, False),                                 # no page open
    ([{"action": "navigate", "url": "https://example.com/"}, {"action": "click", "ref": "e3-d"}], True, True),
    ([{"action": "click", "ref": "e3-d"}, {"action": "navigate", "url": "https://example.com/"}], True, True),
    ([{"action": "navigate", "url": "https://127.0.0.1/"}], True, True),
    ([{"action": "press", "key": "F12"}], True, True),
    ([{"action": "exec", "cmd": "rm"}], True, True),
    ([], True, True),
    ([{"action": "scroll"}] * 30, True, True),
])
def test_plan_fails_closed(steps, agent, has_page):
    with pytest.raises(PlanError):
        _plan(steps, agent=agent, has_page=has_page)


class _Dyn(Tool):
    id = "dyn"
    description = "d"
    risk_level = ToolRiskLevel.high
    accepts_approval_flag = True
    needs_context = True
    input_schema = {"type": "object", "properties": {"sensitive": {"type": "boolean"}}, "required": ["sensitive"],
                    "additionalProperties": False}

    def __init__(self):
        self.seen = []

    async def approval_needed(self, arguments, context):
        return arguments["sensitive"]

    async def execute(self, arguments, *args):
        self.seen.append(dict(arguments))
        return "ran"


async def test_executor_dynamic_approval_and_flag_cannot_be_forged():
    registry = ToolRegistry()
    tool = _Dyn()
    from app.tools import registry as reg
    reg._TOOLS["dyn"] = tool
    try:
        ctx = ToolContext(user_id=1)
        asked = []

        async def deny(t, a):
            asked.append(a)
            return False, "no"

        async def allow(t, a):
            return True, "yes"

        free = await ToolExecutor(registry, ctx, deny).execute("dyn", {"sensitive": False})
        assert free.success and not asked and "_approved" not in tool.seen[-1]
        denied = await ToolExecutor(registry, ctx, deny).execute("dyn", {"sensitive": True})
        assert not denied.success and asked
        no_gate = await ToolExecutor(registry, ctx, None).execute("dyn", {"sensitive": True})
        assert not no_gate.success
        forged = await ToolExecutor(registry, ctx, allow).execute("dyn", {"sensitive": False, "_approved": True})
        assert not forged.success and "unknown argument" in forged.output  # the model cannot supply the flag
        ok = await ToolExecutor(registry, ctx, allow).execute("dyn", {"sensitive": True})
        assert ok.success and tool.seen[-1].get("_approved") is True
    finally:
        reg._TOOLS.pop("dyn", None)


def test_browser_tool_registered_and_only_browser_agent_has_it():
    from app.agents.registry import list_builtin_agents
    assert ToolRegistry().get("browser") is not None
    holders = [a.id for a in list_builtin_agents() if a.allowed_tool_ids and "browser" in a.allowed_tool_ids]
    assert holders == ["browser_agent"]


def _driver():
    import importlib.util
    import sys
    from pathlib import Path
    base = Path(__file__).resolve().parents[2] / "app" / "browser"
    sys.path.insert(0, str(base))  # the driver imports its sibling policy module
    spec = importlib.util.spec_from_file_location("browser_driver_under_test", base / "driver.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("request_line", [
    b"CONNECT 127.0.0.1:443 HTTP/1.1", b"CONNECT localhost:443 HTTP/1.1", b"CONNECT 10.1.2.3:443 HTTP/1.1",
    b"CONNECT 169.254.169.254:443 HTTP/1.1", b"CONNECT example.com:8080 HTTP/1.1",
    b"CONNECT blocked.test:443 HTTP/1.1", b"GET http://example.com/ HTTP/1.1",
])
async def test_container_proxy_denies_internal_and_disallowed_targets(request_line):
    import asyncio
    proxy = _driver().FilteringProxy(blocked=["blocked.test"], allow_http=False, byte_budget=1000)
    await proxy.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(request_line + b"\r\nHost: x\r\n\r\n")
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(200), 5)
    writer.close()
    assert answer.startswith(b"HTTP/1.1 403"), answer
    proxy._server.close()


def test_browser_docker_args_fail_closed_and_are_locked_down(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.core.config import get_settings
    from app.workers.browser_support import build_browser_docker_args
    s = get_settings()
    sandbox = SimpleNamespace(id=1, memory_limit_mb=None, cpu_limit=None)
    monkeypatch.setattr(s, "browser_enabled", False)
    with pytest.raises(ValueError):
        build_browser_docker_args(sandbox, tmp_path)
    monkeypatch.setattr(s, "browser_enabled", True)
    monkeypatch.setattr(s, "browser_network", "")
    with pytest.raises(ValueError):  # enabled but no egress network configured
        build_browser_docker_args(sandbox, tmp_path)
    monkeypatch.setattr(s, "browser_network", "browser-egress")
    args = build_browser_docker_args(sandbox, tmp_path)
    joined = " ".join(args)
    for needle in ("--cap-drop ALL", "--read-only", "no-new-privileges:true", "--user 1000:1000", "--network browser-egress",
                   "readonly=true", "--pids-limit"):
        assert needle in joined
    assert "--privileged" not in joined and "docker.sock" not in joined and "--network host" not in joined
