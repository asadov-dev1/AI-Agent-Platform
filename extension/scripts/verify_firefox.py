"""Real-browser verification of dist/firefox in a disposable Firefox profile.

    .venv/bin/python extension/scripts/verify_firefox.py http://127.0.0.1:8110

Drives the installed Firefox over WebDriver BiDi (webExtension.install as a
temporary add-on) against the ISOLATED E2E API only. The profile and the
verification copy live under .e2e/ (the snap Firefox cannot read /tmp) and are
deleted afterwards. A throwaway platform user is created; keys are never printed.

The verification copy differs from dist/firefox ONLY by listing the one
loopback API host in host_permissions: headless automation cannot answer
Firefox's permission doorhanger. Everything else is the built artifact.
The pattern is port-less (http://127.0.0.1/*), the same one the extension
requests on Firefox (originPermissionPattern): Firefox lists a port-qualified
grant but never matches it (Mozilla bug 1362809), leaving requests CORS-blocked.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

import websockets

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8110"
U = urlparse(API)
if U.hostname not in ("127.0.0.1", "localhost") or U.port == 8001:
    sys.exit("refusing: isolated loopback API only")
ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "extension" / "dist" / "firefox"
WORK = ROOT / ".e2e" / f"firefox-verify-{secrets.token_hex(4)}"
ADDON_ID = "ai-agent-platform@extension.local"
EXT_UUID = str(uuid.uuid4())
PATTERN = f"{U.scheme}://{U.hostname}/*"  # what originPermissionPattern() returns on Firefox
BASE = f"moz-extension://{EXT_UUID}"
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}{' — ' + detail if detail else ''}", flush=True)


def api(path: str, method: str = "GET", token: str | None = None, body: dict | None = None):
    req = urllib.request.Request(f"{API}{path}", method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        return e.code, None


class Bidi:
    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def cmd(self, method: str, **params):
        self.n += 1
        mid = self.n
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == mid:
                if msg.get("type") == "error":
                    raise RuntimeError(f"{method}: {msg.get('error')}: {msg.get('message')}")
                return msg["result"]

    async def js(self, ctx: str, fn: str, *args, activate: bool = False):
        """Calls an async function in a browsing context; returns its JSON-encoded value."""
        res = await self.cmd("script.callFunction", functionDeclaration=f"async (...a) => JSON.stringify(await ({fn})(...a))",
                             target={"context": ctx}, awaitPromise=True, userActivation=activate,
                             arguments=[{"type": "string", "value": json.dumps(a)} for a in args])
        if res.get("type") == "exception":
            raise RuntimeError(res["exceptionDetails"]["text"])
        v = res["result"].get("value")
        return json.loads(v) if isinstance(v, str) else None

    async def goto(self, ctx: str, url: str):
        if url.startswith("moz-extension:"):
            # BiDi refuses navigating to moz-extension URLs; extension pages may
            # navigate among themselves (same origin), so do it from inside.
            await self.js(ctx, "(u) => { location.assign(JSON.parse(u)); return true; }", url)
            await asyncio.sleep(0.5)
            await self.wait(ctx, "(u) => location.href === JSON.parse(u) && document.readyState === 'complete'", 15, url)
            return
        await self.cmd("browsingContext.navigate", context=ctx, url=url, wait="complete")

    async def click(self, ctx: str, selector: str):
        """A real pointer click through Firefox's input pipeline (counts as user input)."""
        r = await self.js(ctx, "(s) => { const e = document.querySelector(JSON.parse(s)); e.scrollIntoView(); const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }", selector)
        await self.cmd("input.performActions", context=ctx, actions=[{"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}, "actions": [
            {"type": "pointerMove", "x": int(r[0]), "y": int(r[1])}, {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]}])

    async def open_extension_tab(self, url: str) -> str:
        """Opens the first extension page from the browser chrome (system scope)."""
        chrome = (await self.cmd("browsingContext.getTree", **{"moz:scope": "chrome"}))["contexts"][0]["context"]
        await self.cmd("script.callFunction", target={"context": chrome}, awaitPromise=False, arguments=[{"type": "string", "value": url}],
                       functionDeclaration="(u) => { gBrowser.selectedTab = gBrowser.addTab(u, { triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal() }); }")
        for _ in range(50):
            for c in (await self.cmd("browsingContext.getTree"))["contexts"]:
                if c["url"].startswith(url.split("/options")[0]):
                    return c["context"]
            await asyncio.sleep(0.2)
        raise RuntimeError("extension tab did not open")

    async def wait(self, ctx: str, predicate: str, timeout: float = 20.0, arg=None):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if await self.js(ctx, predicate, arg):
                    return True
            except RuntimeError:
                pass
            await asyncio.sleep(0.3)
        return False


async def main() -> int:
    username = f"extverify_ff_{int(time.time())}"
    password = f"Ext-verify-{secrets.token_urlsafe(9)}-Aa1!"
    api("/api/v1/auth/register", "POST", body={"username": username, "password": password})
    token = api("/api/v1/auth/login", "POST", body={"username": username, "password": password})[1]["access_token"]
    check("throwaway user registered and logged in on the isolated API", bool(token))

    ext = WORK / "ext"
    profile = WORK / "profile"
    shutil.copytree(DIST, ext)
    profile.mkdir(parents=True)
    mf = json.loads((ext / "manifest.json").read_text())
    mf["host_permissions"] = [PATTERN]
    (ext / "manifest.json").write_text(json.dumps(mf))
    (profile / "user.js").write_text(
        f'user_pref("extensions.webextensions.uuids", {json.dumps(json.dumps({ADDON_ID: EXT_UUID}))});\n'
        'user_pref("browser.shell.checkDefaultBrowser", false);\n'
        'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
        'user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);\n'
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["firefox", "--headless", "--no-remote", "--profile", str(profile), f"--remote-debugging-port={port}", "--remote-allow-system-access"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={**os.environ, "MOZ_REMOTE_ALLOW_SYSTEM_ACCESS": "1"})
    try:
        for _ in range(100):
            try:
                ws = await websockets.connect(f"ws://127.0.0.1:{port}/session", max_size=None)
                break
            except OSError:
                await asyncio.sleep(0.3)
        else:
            check("firefox remote agent reachable", False)
            return 1
        b = Bidi(ws)
        sess = await b.cmd("session.new", capabilities={"alwaysMatch": {"acceptInsecureCerts": False}})
        print(f"browser {sess['capabilities']['browserName']} {sess['capabilities']['browserVersion']}")
        installed = await b.cmd("webExtension.install", extensionData={"type": "path", "path": str(ext)})
        check("extension installs as a temporary add-on", installed.get("extension") == ADDON_ID, installed.get("extension", ""))
        shipped = json.loads((DIST / "manifest.json").read_text())
        check("shipped manifest has no static host permissions", not shipped.get("host_permissions"), json.dumps(shipped["permissions"]))
        check("Firefox sidebar_action declared for the side panel", shipped.get("sidebar_action", {}).get("default_panel") == "sidepanel/sidepanel.html")

        ctx = await b.open_extension_tab(f"{BASE}/options/options.html")
        await b.wait(ctx, "() => document.readyState === 'complete' && !!document.querySelector('#base-url')")
        storage = lambda keys: b.js(ctx, "(k) => browser.storage.local.get(JSON.parse(k))", keys)

        # --- authentication: device pairing ---------------------------------
        await b.js(ctx, "(u) => { document.querySelector('#base-url').value = JSON.parse(u); return true; }", API)
        await b.click(ctx, "#connect-btn")
        if not await b.wait(ctx, "() => !document.querySelector('#pairing').hidden"):
            status = await b.js(ctx, "() => document.querySelector('#status').textContent")
            diag = await b.js(ctx, """async (o) => { try { await fetch(JSON.parse(o) + '/health', { credentials: 'omit' }); return 'ok'; } catch (e) { return String(e); } }""", API)
            check("pairing started (extension page → platform API)", False, f"UI: {status!r}; plain fetch from the extension page: {diag}")
            # Local-only checks still run: the redaction preview needs no network.
            pid = str(uuid.uuid4())
            secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234"
            pending = {"action": "summarize", "page": {"url": f"{API}/health", "title": "Verify page"}, "host": U.hostname,
                       "created": int(time.time() * 1000), "projects": [],
                       "content": {"selection": "", "host": U.hostname, "pageContent": f"Card 4111 1111 1111 1111, key {secret}. The quarterly plan is ready."}}
            await b.js(ctx, "(id, p) => (browser.storage.session ?? browser.storage.local).set({ ['pending:' + JSON.parse(id)]: JSON.parse(p) }).then(() => true)", pid, pending)
            await b.goto(ctx, f"{BASE}/confirm/confirm.html?id={pid}")
            await b.wait(ctx, "() => document.querySelector('#preview').value.length > 0")
            preview = await b.js(ctx, "() => document.querySelector('#preview').value")
            check("redaction preview (local): card number and API key removed, text kept",
                  "quarterly plan" in preview and "4111 1111" not in preview and secret not in preview, " ".join(preview.split())[:120])
            await b.goto(ctx, f"{BASE}/sidepanel/sidepanel.html")
            check("side panel renders the disconnected state", await b.wait(ctx, "() => !document.querySelector('#disconnected').hidden", 10))
            print("NOT TESTED (needs API access): key redemption, side panel data, submit, sign-out, 401 handling")
            await b.cmd("session.end")
            return 1
        perm = await b.js(ctx, "(o) => browser.permissions.contains({ origins: [JSON.parse(o)] })", PATTERN)
        granted = await b.js(ctx, "() => browser.permissions.getAll().then(p => p.origins)")
        check("host access for exactly the typed host (port-less on Firefox)", perm is True and granted == [PATTERN], json.dumps(granted))
        other = await b.js(ctx, "() => browser.permissions.contains({ origins: ['https://example.com/*'] })")
        check("no access to other origins", other is False)
        code = (await b.js(ctx, "() => document.querySelector('#user-code').textContent")).strip()
        st, info = api(f"/api/v1/extension/pairing/{code}", token=token)
        check("platform shows the pending pairing (browser=firefox)", st == 200 and info["browser"] == "firefox", f"status {st}")
        _, dec = api(f"/api/v1/extension/pairing/{code}/decision", "POST", token, {"approve": True, "page_content": True})
        check("user approves the pairing", (dec or {}).get("status") == "approved")
        ok = await b.wait(ctx, "() => document.querySelector('#status').textContent === 'Connected.'", 25)
        s = await storage(["key", "baseUrl"])
        key = s.get("key") or ""
        check("extension redeemed a key into browser.storage.local", ok and len(key) > 20 and s.get("baseUrl") == API)
        html = await b.js(ctx, "() => document.documentElement.outerHTML")
        check("options page never renders the key", key not in html)

        # --- page-context permission boundary ---------------------------------
        page = (await b.cmd("browsingContext.create", type="tab"))["context"]
        await b.goto(page, f"{API}/health")
        host = await b.js(ctx, """async (u) => { const t = (await browser.tabs.query({})).find((x) => x.url?.startsWith(JSON.parse(u)));
            try { return (await browser.scripting.executeScript({ target: { tabId: t.id }, func: () => location.host }))[0].result; }
            catch (e) { return 'error: ' + e.message; } }""", f"{API}/health")
        # Informational, not a product path: the extension reads pages through
        # activeTab after a user gesture, never through the platform host grant.
        print(f"INFO script injection into the platform tab via the host grant: {host}")
        await b.goto(page, f"http://localhost:{U.port}/health")
        denied = await b.js(ctx, """async (u) => { const t = (await browser.tabs.query({})).find((x) => x.url?.startsWith(JSON.parse(u)));
            if (!t) return 'tab URL hidden from the extension (no host permission)';
            try { await browser.scripting.executeScript({ target: { tabId: t.id }, func: () => document.body.innerText }); return 'read'; } catch (e) { return String(e.message); } }""",
                             f"http://localhost:{U.port}/health")
        check("page content of a non-granted origin cannot be read without a user gesture",
              denied.startswith("tab URL hidden") or "permission" in denied.lower(), str(denied)[:90])
        await b.cmd("browsingContext.close", context=page)

        # --- redaction preview -> background -> API ----------------------------
        secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234"
        pid = str(uuid.uuid4())
        pending = {"action": "summarize", "page": {"url": f"{API}/health", "title": "Verify page"}, "host": U.hostname,
                   "created": int(time.time() * 1000), "projects": [],
                   "content": {"selection": "", "host": U.hostname,
                               "pageContent": f"Card 4111 1111 1111 1111, key {secret}. The quarterly plan is ready."}}
        await b.js(ctx, "(id, p) => (browser.storage.session ?? browser.storage.local).set({ ['pending:' + JSON.parse(id)]: JSON.parse(p) }).then(() => true)",
                   pid, pending)
        await b.goto(ctx, f"{BASE}/confirm/confirm.html?id={pid}")
        await b.wait(ctx, "() => document.querySelector('#preview').value.length > 0")
        preview = await b.js(ctx, "() => document.querySelector('#preview').value")
        check("preview shows the page text", "quarterly plan" in preview)
        check("preview has the card number and API key removed", "4111 1111" not in preview and secret not in preview, " ".join(preview.split())[:120])
        check("redaction count shown", "sensitive item" in await b.js(ctx, "() => document.querySelector('#redactions').textContent"))
        await b.js(ctx, "() => { window.close = () => { document.body.dataset.closed = '1'; }; return true; }")
        await b.click(ctx, "#approve")
        check("confirm → background → POST /extension/actions succeeded", await b.wait(ctx, "() => document.body.dataset.closed === '1'", 25),
              await b.js(ctx, "() => document.querySelector('#error').textContent"))
        _, convs = api("/api/v1/conversations?limit=20", token=token)
        conv = (convs or [None])[0]
        check("a conversation was created for the user", conv is not None)
        msgs = json.dumps(api(f"/api/v1/conversations/{conv['id']}/messages?limit=50", token=token)[1]) if conv else ""
        check("server received redacted content only", "quarterly plan" in msgs and secret not in msgs and "4111 1111" not in msgs)

        # --- side panel (sidebar document) ------------------------------------------
        await b.goto(ctx, f"{BASE}/sidepanel/sidepanel.html")
        check("side panel lists the conversation and opens its thread",
              await b.wait(ctx, "() => document.querySelectorAll('#messages .msg').length >= 1", 15))
        await b.js(ctx, "() => { document.querySelector('#tab-tasks').click(); return true; }")
        check("tasks tab loads from the API", await b.wait(ctx, "() => document.querySelectorAll('#view-tasks li').length >= 1", 15))

        # --- error handling: unreachable platform -----------------------------------
        await b.js(ctx, "() => browser.storage.local.set({ baseUrl: 'http://127.0.0.1:9', lastResult: null }).then(() => true)")
        await b.goto(ctx, f"{BASE}/sidepanel/sidepanel.html")
        ok = await b.wait(ctx, "() => /could not be reached|did not respond/.test(document.querySelector('#banner').textContent)", 30)
        check("unreachable platform → clear error banner, key kept", ok and bool((await storage(["key"])).get("key")))
        await b.js(ctx, "(a) => browser.storage.local.set({ baseUrl: JSON.parse(a), lastResult: null }).then(() => true)", API)

        # --- sign-out ------------------------------------------------------------------
        conn_id = (await storage(["connectionId"])).get("connectionId")
        await b.goto(ctx, f"{BASE}/options/options.html")
        await b.wait(ctx, "() => !document.querySelector('#manage').hidden")
        await b.click(ctx, "#disconnect")
        await b.wait(ctx, "() => /Disconnected and revoked/.test(document.querySelector('#status').textContent)")
        after = await storage(["key", "connectionId"])
        check("sign-out clears the key locally", not after.get("key") and not after.get("connectionId"))
        _, conns = api("/api/v1/extension/connections", token=token)
        row = next((c for c in conns or [] if c["id"] == conn_id), None)
        check("sign-out revoked the connection on the server", row is None or bool(row.get("revoked_at")) or row.get("status") == "revoked")
        check("the old key is rejected after sign-out", api("/api/v1/extension/status", token=key)[0] == 401)

        # --- revoked key -> 401 handling ------------------------------------------------
        await b.js(ctx, "(a, k) => browser.storage.local.set({ baseUrl: JSON.parse(a), key: JSON.parse(k) }).then(() => true)", API, key)
        await b.goto(ctx, f"{BASE}/sidepanel/sidepanel.html")
        await b.wait(ctx, "() => !document.querySelector('#disconnected').hidden", 15)
        await asyncio.sleep(1.5)
        check("revoked key → 401 → extension forgets the key", not (await storage(["key"])).get("key"))
        msg = await b.js(ctx, "() => document.querySelector('#banner').textContent")
        check("revoked key → side panel keeps telling the user to reconnect", "revoked or expired" in (msg or ""), json.dumps(msg))
        await b.cmd("session.end")
    except Exception as e:  # noqa: BLE001 - report, never mask
        check("harness completed", False, repr(e)[:200])
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(WORK, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} checks passed")
    return 1 if failed else 0


sys.exit(asyncio.run(main()))
