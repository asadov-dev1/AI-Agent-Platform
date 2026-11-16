"""Turns a finished browser sandbox run into the action's recorded outcome.

Idempotent and safe to call from the worker, a read path or both: a
compare-and-set on the action's open status decides which caller records
the result. The sandbox row's stdout (which carries the screenshot and the
session's cookies for a moment) is scrubbed to a one-line summary once the
result has been ingested, so credentials never rest in the generic sandbox
table.
"""
import base64
import json

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser import policy
from app.code.crypto import encrypt_token
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.sandbox.models import Sandbox
from app.repositories.browser_repository import BrowserRepository

logger = get_logger(__name__)
RESULT_MARKER = "@@BROWSER_RESULT@@"
_BLOCKING_CODES = {"approval_required", "credential_blocked", "policy_violation", "blocked_link"}
_KEEP = (
    "ref", "tag", "type", "role", "text", "name", "placeholder", "label", "value", "href", "aria_label", "title",
    "autocomplete", "in_form", "form_method", "is_submit", "in_viewport", "checked", "options", "x", "y", "w", "h",
)
_TERMINAL = {"completed", "failed", "timed_out", "terminated"}


def _parse(stdout: str | None) -> dict | None:
    if not stdout or RESULT_MARKER not in stdout:
        return None
    try:
        data = json.loads(stdout.rsplit(RESULT_MARKER, 1)[1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    return data if isinstance(data, dict) else None


def _compact(elements) -> list[dict]:
    out = []
    for el in (elements or [])[:150]:
        if isinstance(el, dict) and isinstance(el.get("ref"), str):
            item = {k: el[k] for k in _KEEP if k in el}
            if isinstance(item.get("href"), str):
                item["href"] = item["href"][:300]
            out.append(item)
    return out


async def ingest(session: AsyncSession, sandbox: Sandbox) -> None:
    repo = BrowserRepository(session)
    action = await repo.get_action_by_sandbox(sandbox.id)
    if action is None or action.status not in ("queued", "running"):
        return
    if sandbox.status not in _TERMINAL:
        return
    settings = get_settings()
    result = _parse(sandbox.stdout) if sandbox.status == "completed" else None
    if sandbox.status == "terminated":
        status, error_code, error = "cancelled", "cancelled", "Cancelled by the user."
    elif sandbox.status == "timed_out":
        status, error_code, error = "timed_out", "timeout", "The browser action timed out."
    elif result is None:
        status, error_code = "failed", "runtime_error"
        error = "The browser runtime did not return a result."
        logger.warning("browser_action_no_result", extra={"action_id": action.id, "sandbox_status": sandbox.status})
    elif result.get("ok"):
        status, error_code, error = "completed", None, None
    else:
        code = str(result.get("error_code") or "browser_error")[:32]
        status = "blocked" if code in _BLOCKING_CODES else "failed"
        error_code, error = code, str(result.get("error") or "")[:500]
    if not await repo.claim_for_finalize(action.id, status):
        return
    browser_session = await repo.get_session(action.session_id, action.owner_id)
    violations = [str(v)[:200] for v in (result or {}).get("violations", [])[:10]]
    action.error_code, action.error, action.violations = error_code, error, violations
    action.results = [
        {k: (str(v)[:2000] if k == "text" else v) for k, v in step.items() if k in ("action", "ok", "detail", "text", "sensitive")}
        for step in (result or {}).get("steps", [])[:20] if isinstance(step, dict)
    ]
    if result and not violations:
        page = result.get("page") if isinstance(result.get("page"), dict) else {}
        url = result.get("url")
        try:
            allowed = policy.effective_allowed(
                settings.browser_allowed_domain_list, browser_session.allowed_domains if browser_session else []
            )
            if isinstance(url, str):
                policy.validate_url(url, allowed, settings.browser_blocked_domain_list, allow_http=settings.browser_allow_http)
        except policy.BrowserPolicyError:
            url = None  # fail closed: a page outside policy is never recorded as the session's location
        if url:
            action.url = url[:2000]
            action.title = str(page.get("title") or "")[:300]
            action.page_text = str(page.get("text") or "")[:20000]
            action.elements = _compact(result.get("elements"))
            shot = result.get("screenshot_b64")
            if isinstance(shot, str):
                try:
                    raw = base64.b64decode(shot, validate=True)
                    if len(raw) <= settings.browser_screenshot_max_bytes:
                        action.screenshot = raw
                except ValueError:
                    pass
            if browser_session is not None and browser_session.status == "active":
                browser_session.current_url = action.url
                browser_session.title = action.title
                browser_session.last_elements = action.elements
                state = result.get("storage_state")
                if isinstance(state, dict):
                    browser_session.storage_state_enc = encrypt_token(settings, json.dumps(state))
    if browser_session is not None:
        browser_session.action_count = (browser_session.action_count or 0) + 1
    await session.execute(
        update(Sandbox).where(Sandbox.id == sandbox.id).values(stdout=f"browser action #{action.id}: {status}")
    )
    logger.info("browser_action_finalized", extra={"action_id": action.id, "status": status, "error_code": error_code})


async def finalize_browser_sandbox(sandbox_id: int) -> None:
    async with new_worker_session_context() as session:
        repo = BrowserRepository(session)
        sandbox = await repo.sandbox(sandbox_id)
        if sandbox is None or sandbox.runtime != "browser":
            return
        await ingest(session, sandbox)
        await session.commit()
