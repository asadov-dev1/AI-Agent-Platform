"""In-container browser driver (runs inside the dedicated browser runtime).

NOT imported by the application: the worker copies this file and
``policy.py`` into the run's workspace and starts it in the browser
container (see app/workers/browser_support.py). One run = one container:
restore the session's storage state, open the session's URL, execute a short
batch of steps, then emit one JSON document on stdout (prefixed by
RESULT_MARKER) containing the page snapshot, a screenshot and the new
storage state. Nothing persists in the container.

Network containment: Chromium is forced through a loopback filtering proxy
(below) and its own DNS is disabled, so EVERY connection -- navigations,
redirects, subresources, websockets -- is checked by one piece of code that
resolves the host itself, requires every address to be public, and connects
to that exact IP (no DNS rebinding). Top-level navigations are additionally
checked against the session's allowed-domain list. Violations fail closed.
"""
import asyncio
import base64
import json
import socket
import sys
from urllib.parse import urlsplit

sys.path.insert(0, "/workspace/src")
import policy  # noqa: E402  (shipped next to this file)

RESULT_MARKER = "@@BROWSER_RESULT@@"
KEYS = {"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "Space", "Backspace"}
MAX_ELEMENTS = 120

_DESCRIBE = """(el) => {
  const form = el.closest('form');
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  const lbl = (el.labels && el.labels[0]) ? el.labels[0].innerText : '';
  const text = ((el.innerText || el.value || el.getAttribute('alt') || '') + '').trim().replace(/\\s+/g, ' ').slice(0, 120);
  const isSubmit = (tag === 'button' && (type === 'submit' || (type === '' && !!form))) ||
                   (tag === 'input' && (type === 'submit' || type === 'image'));
  const r = el.getBoundingClientRect();
  return {
    tag, type, role: el.getAttribute('role') || '', text,
    name: el.getAttribute('name') || el.id || '', placeholder: el.getAttribute('placeholder') || '',
    label: (lbl || '').trim().slice(0, 80),
    value: (tag === 'input' && type !== 'password') ? (el.value || '').slice(0, 60) : '',
    href: tag === 'a' ? (el.href || '') : '', aria_label: el.getAttribute('aria-label') || '',
    title: el.getAttribute('title') || '', autocomplete: el.getAttribute('autocomplete') || '',
    in_form: !!form, form_method: form ? (form.getAttribute('method') || 'get') : '',
    form_action: form ? (form.action || '') : '', is_submit: isSubmit,
    in_viewport: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth,
    x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
    checked: !!el.checked,
    options: tag === 'select' ? Array.from(el.options).slice(0, 20).map(o => o.text.trim().slice(0, 60)) : undefined,
  };
}"""

_SNAPSHOT = """(max) => {
  const sel = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],' +
              '[role=menuitem],[role=tab],[onclick],[contenteditable=true]';
  document.querySelectorAll('[data-bref]').forEach(e => e.removeAttribute('data-bref'));
  const hash = (s) => { let h = 5381; for (const c of s) h = ((h << 5) + h + c.charCodeAt(0)) >>> 0; return h.toString(36).slice(0, 4); };
  const describe = %s;
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= max) break;
    const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
    if (cs.visibility === 'hidden' || cs.display === 'none' || r.width < 1 || r.height < 1 || el.disabled) continue;
    if (el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'hidden') continue;
    const d = describe(el);
    const ref = 'e' + out.length + '-' + hash([d.tag, d.type, d.text, d.name].join('|'));
    el.setAttribute('data-bref', ref); d.ref = ref; out.push(d);
  }
  return out;
}""" % _DESCRIBE

_PAGE = """(maxChars) => ({
  title: document.title || '',
  text: (document.body ? document.body.innerText : '').replace(/\\n{3,}/g, '\\n\\n').slice(0, maxChars),
  headings: Array.from(document.querySelectorAll('h1,h2,h3')).slice(0, 30)
    .map(h => ({level: h.tagName, text: (h.innerText || '').trim().slice(0, 120)})),
  forms: document.forms.length,
  scroll_y: Math.round(scrollY), scroll_height: document.documentElement.scrollHeight,
})"""


class StepError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _resolve_ip(host: str, blocked) -> str:
    policy.check_host(host, blocked=blocked, enforce_allowed=False)
    infos = socket.getaddrinfo(host.strip("[]"), None, type=socket.SOCK_STREAM)
    addresses = sorted({i[4][0] for i in infos})
    if not addresses or not all(policy.is_public_ip(a) for a in addresses):
        raise policy.BrowserPolicyError("not a public internet address")
    return ([a for a in addresses if ":" not in a] or addresses)[0]


class FilteringProxy:
    """Loopback HTTP/CONNECT proxy that connects only to validated public IPs."""

    def __init__(self, blocked, allow_http: bool, byte_budget: int):
        self.blocked, self.allow_http, self.budget = blocked, allow_http, byte_budget
        self.denied: list[str] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _pipe(self, reader, writer) -> None:
        try:
            while self.budget > 0:
                data = await reader.read(65536)
                if not data:
                    break
                self.budget -= len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    async def _open(self, host: str, port: int):
        try:
            ip = await asyncio.get_running_loop().run_in_executor(None, _resolve_ip, host, self.blocked)
        except (policy.BrowserPolicyError, OSError):
            self.denied.append(host)
            raise
        return await asyncio.open_connection(ip, port)

    async def _handle(self, reader, writer) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, target, _ = line.split(" ", 2)
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                if port != "443":
                    self.denied.append(host)
                    raise policy.BrowserPolicyError("port")
                up_r, up_w = await self._open(host, 443)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(self._pipe(reader, up_w), self._pipe(up_r, writer))
            elif self.allow_http and target.startswith("http://"):
                parts = urlsplit(target)
                if (parts.port or 80) != 80:
                    raise policy.BrowserPolicyError("port")
                up_r, up_w = await self._open(parts.hostname or "", 80)
                path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
                rest = head.split(b"\r\n", 1)[1]
                up_w.write(f"{method} {path} HTTP/1.1\r\n".encode("latin-1") + rest)
                await up_w.drain()
                await asyncio.gather(self._pipe(reader, up_w), self._pipe(up_r, writer))
            else:
                self.denied.append(target[:80])
                raise policy.BrowserPolicyError("plain http")
        except Exception:
            try:
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()


async def _describe(loc) -> dict:
    return await loc.evaluate(_DESCRIBE)


async def _resolve(page, ref: str):
    if not isinstance(ref, str) or not ref.startswith("e") or '"' in ref or len(ref) > 20:
        raise StepError("bad_ref", "Invalid element reference.")
    loc = page.locator(f'[data-bref="{ref}"]')
    if await loc.count() != 1:
        raise StepError("stale_ref", f"Element {ref} is not on the page any more; take a fresh snapshot.")
    return loc, await _describe(loc)


async def run_step(page, step: dict, req: dict, allowed, blocked) -> dict:
    action = step.get("action")
    allow = bool(req.get("allow_sensitive"))
    agent = bool(req.get("agent"))
    if action == "navigate":
        url = policy.validate_url(step.get("url", ""), allowed, blocked, allow_http=bool(req.get("allow_http")))
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        return {"action": action, "ok": True, "detail": "opened"}
    if action == "click":
        loc, el = await _resolve(page, step.get("ref"))
        if policy.blocked_link(el.get("href")):
            raise StepError("blocked_link", "That link type (mailto/tel/javascript/...) is not allowed.")
        category = policy.classify_click(el)
        if category and not allow:
            raise StepError("approval_required", f"Clicking this control is a sensitive action ({category}).")
        await loc.click(timeout=8000)
        return {"action": action, "ok": True, "detail": f"clicked {el.get('text') or el.get('tag')}"[:200],
                "sensitive": category}
    if action == "fill":
        loc, el = await _resolve(page, step.get("ref"))
        text = step.get("text", "")
        credential = policy.is_credential_field(el)
        if credential and agent:
            raise StepError("credential_blocked", "Agents may not type into password, card or secret fields.")
        category = None
        if step.get("submit"):
            category = policy.classify_enter(el)
            if category and not allow:
                raise StepError("approval_required", f"Submitting this form is a sensitive action ({category}).")
        await loc.fill(text, timeout=8000)
        if step.get("submit"):
            await loc.press("Enter")
        return {"action": action, "ok": True, "sensitive": category,
                "detail": "typed (redacted)" if credential else f"typed {len(text)} characters"}
    if action == "select":
        loc, _ = await _resolve(page, step.get("ref"))
        await loc.select_option(label=step.get("text", ""), timeout=8000)
        return {"action": action, "ok": True, "detail": "selected"}
    if action == "press":
        key = step.get("key")
        if key not in KEYS:
            raise StepError("bad_key", "Key not allowed.")
        if key == "Enter":
            active = page.locator(":focus")
            if await active.count() == 1:
                el = await _describe(active)
                category = policy.classify_enter(el) or (policy.classify_click(el) if el.get("is_submit") else None)
                if category and not allow:
                    raise StepError("approval_required", f"Pressing Enter here submits a form ({category}).")
        await page.keyboard.press(key)
        return {"action": action, "ok": True, "detail": key}
    if action == "scroll":
        amount = 700 if step.get("direction", "down") == "down" else -700
        await page.mouse.wheel(0, amount)
        return {"action": action, "ok": True, "detail": step.get("direction", "down")}
    if action == "wait":
        await page.wait_for_timeout(min(int(step.get("ms", 1000)), 5000))
        return {"action": action, "ok": True, "detail": "waited"}
    if action == "extract":
        if step.get("ref"):
            loc, _ = await _resolve(page, step["ref"])
        else:
            loc = page.locator(str(step.get("selector") or "body")[:200]).first
        text = (await loc.inner_text(timeout=8000))[: int(req.get("max_text_chars", 8000))]
        return {"action": action, "ok": True, "detail": "extracted", "text": text}
    raise StepError("bad_action", f"Unknown action: {action}")


async def main() -> int:
    from playwright.async_api import async_playwright

    req = json.load(open("/workspace/src/request.json"))
    allowed = policy.normalize_domains(req.get("allowed_domains"))
    blocked = policy.normalize_domains(req.get("blocked_domains"))
    try:
        state = json.load(open("/workspace/src/state.json"))
    except (OSError, ValueError):
        state = None
    result: dict = {"ok": False, "steps": [], "violations": []}
    proxy = FilteringProxy(blocked, bool(req.get("allow_http")), int(req.get("byte_budget", 60_000_000)))
    await proxy.start()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            args=[
                f"--proxy-server=http://127.0.0.1:{proxy.port}", "--proxy-bypass-list=<-loopback>",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                "--no-sandbox", "--disable-dev-shm-usage", "--disable-extensions", "--disable-webrtc",
                "--disable-features=WebRtcHideLocalIpsWithMdns", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800}, storage_state=state, accept_downloads=False,
            service_workers="block", permissions=[], locale="en-US",
        )
        context.on("page", lambda p: asyncio.ensure_future(p.close()) if len(context.pages) > 1 else None)
        violations: list[str] = result["violations"]

        async def route(r):
            request = r.request
            url = request.url
            scheme = url.split(":", 1)[0].lower()
            if scheme in ("data", "blob", "about"):
                if request.is_navigation_request() and request.frame.parent_frame is None and scheme != "about":
                    violations.append("navigation to " + scheme)
                    return await r.abort()
                return await r.continue_()
            try:
                validated = policy.validate_url(url, (), blocked, allow_http=bool(req.get("allow_http")))
                if request.is_navigation_request() and request.frame.parent_frame is None:
                    policy.check_host(urlsplit(validated).hostname, allowed, blocked)
            except policy.BrowserPolicyError as exc:
                violations.append(f"{str(exc)} ({url.split('?', 1)[0][:120]})")
                return await r.abort()
            return await r.continue_()

        await context.route("**/*", route)
        page = await context.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        page.set_default_timeout(10000)
        try:
            steps = list(req.get("steps") or [])
            if req.get("url") and not (steps and steps[0].get("action") == "navigate"):
                url = policy.validate_url(req["url"], allowed, blocked, allow_http=bool(req.get("allow_http")))
                await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            elif not steps or steps[0].get("action") != "navigate":
                raise StepError("no_page", "No page is open in this session; navigate to a URL first.")
            with_refs = req.get("url") is not None
            if with_refs:
                try:
                    await page.wait_for_load_state("load", timeout=5000)
                except Exception:
                    pass
                await page.evaluate(_SNAPSHOT, MAX_ELEMENTS)  # tags refs for this run
            for step in steps:
                if violations:
                    break
                result["steps"].append(await run_step(page, step, req, allowed, blocked))
            try:
                await page.wait_for_load_state("load", timeout=4000)
            except Exception:
                pass
            if violations or proxy.denied:
                raise StepError("policy_violation", "A request was blocked by the browser security policy.")
            result["ok"] = True
        except StepError as exc:
            result.update(error_code=exc.code, error=exc.message)
            result["steps"].append({"action": "error", "ok": False, "detail": exc.message})
        except policy.BrowserPolicyError as exc:
            result.update(error_code="policy_violation", error=str(exc))
        except Exception as exc:  # noqa: BLE001 -- reported, never raised: the result is the contract
            result.update(error_code="browser_error", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        try:
            if not page.url.startswith("about:") and not violations:
                final = page.url
                policy.validate_url(final, allowed, blocked, allow_http=bool(req.get("allow_http")))
                result["url"] = final
                result["page"] = await page.evaluate(_PAGE, int(req.get("max_text_chars", 8000)))
                result["elements"] = await page.evaluate(_SNAPSHOT, MAX_ELEMENTS)
                shot = await page.screenshot(type="jpeg", quality=55, full_page=False)
                result["screenshot_b64"] = base64.b64encode(shot).decode()
                result["storage_state"] = await context.storage_state()
        except Exception as exc:  # noqa: BLE001
            result.setdefault("error", f"snapshot failed: {type(exc).__name__}")
        result["violations"] = violations[:5] + [f"denied: {d}" for d in proxy.denied[:5]]
        await browser.close()
    sys.stdout.write("\n" + RESULT_MARKER + json.dumps(result) + "\n")
    return 0  # the JSON result is the contract; failures are reported inside it


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
