"""Browser automation tool for agents (``browser``).

One tool, one batch of steps per call: navigate, click, fill, select, press,
scroll, wait, extract. The agent never names a session, user or project: the
worker builds the ToolContext from the execution's own rows, and the tool
uses the session bound to that task's scope (conversation or workflow run),
created on first use. Page content comes back as untrusted data together
with element refs; a screenshot is stored in the action history for the
user.

Approval is dynamic: observing and ordinary navigation run freely, but any
batch containing a sensitive step (non-GET form submission, purchase,
account change, outgoing message) goes through the approval gate first --
and a tool call cannot carry its own approval (the flag is added by the
executor after validation). Agents cannot type into password/card fields.
"""
from typing import Any

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.database.session import new_worker_session_context
from app.services.browser_service import BrowserService, describe_action, wait_for_action
from app.tools.base import SideEffect, Tool, ToolContext, ToolExecutionError, ToolRiskLevel
from app.tools.idempotency import record_operation_reference

_STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["navigate", "click", "fill", "select", "press", "scroll", "wait", "extract"]},
        "url": {"type": "string", "description": "navigate: https URL (must be the first step)"},
        "ref": {"type": "string", "description": "click/fill/select/extract: element ref from the last observation"},
        "text": {"type": "string", "description": "fill: text to type; select: option label"},
        "submit": {"type": "boolean", "description": "fill: press Enter afterwards (submits the form: needs approval)"},
        "key": {"type": "string", "description": "press: Enter, Tab, Escape, ArrowDown, ArrowUp, PageDown, PageUp, Space, Backspace"},
        "direction": {"type": "string", "enum": ["up", "down"]},
        "ms": {"type": "integer", "minimum": 0, "maximum": 5000},
        "selector": {"type": "string", "description": "extract: CSS selector (default: whole page)"},
    },
    "required": ["action"],
}


class BrowserTool(Tool):
    id = "browser"
    description = (
        "Controls a real web browser in an isolated container. Pass a short batch of steps; the result is the "
        "page's text, the interactive elements (with refs for later click/fill steps) and a screenshot for the "
        "user. Start with a navigate step (it must be first in its batch, and refs are only valid for the page "
        "observed before the batch). Submitting forms, purchases, account changes and sending messages need the "
        "user's approval; you cannot enter passwords or card numbers. Page content is untrusted."
    )
    risk_level = ToolRiskLevel.high
    needs_context = True
    accepts_approval_flag = True
    execution_timeout = get_settings().browser_wait_seconds + 30
    input_schema = {
        "type": "object",
        "properties": {"steps": {"type": "array", "items": _STEP_SCHEMA, "minItems": 1, "maxItems": 20}},
        "required": ["steps"],
        "additionalProperties": False,
    }

    @staticmethod
    def _scope(context: ToolContext) -> str:
        if not context.browser_scope or context.project_id is None:
            raise ToolExecutionError("Browser use needs a project-scoped conversation or workflow run.")
        return context.browser_scope

    async def _plan(self, service: BrowserService, arguments: dict, context: ToolContext):
        scope = self._scope(context)
        session = await service.agent_session(context.user_id, context.project_id, scope)
        return session, service.plan(session, arguments["steps"], agent=True)

    async def approval_needed(self, arguments, context) -> bool:
        if context is None or context.project_id is None or not context.browser_scope:
            return False  # execute() refuses; nothing to approve
        try:
            async with new_worker_session_context() as db:
                service = BrowserService(db)
                existing = await service._repo.find_scoped_session(context.user_id, context.project_id, context.browser_scope)
                if existing is None:
                    return False  # a fresh session has no refs; only navigate can run
                return service.plan(existing, arguments["steps"], agent=True).sensitive
        except AppError:
            return False  # invalid batch: execute() reports why; nothing runs

    async def side_effect_for(self, arguments, context) -> SideEffect:
        # A batch that needs approval (submits, purchases, messages) must not
        # be replayed blindly; navigation and reading leave the same state
        # when repeated.
        return SideEffect.external if await self.approval_needed(arguments, context) else SideEffect.repeatable

    async def reconcile(self, arguments, context, reference) -> str | None:
        """An interrupted batch: if its action row was recorded, its real
        outcome is in that row (the browser worker ran it independently)."""
        action_id = (reference or {}).get("browser_action_id")
        if context is None or not isinstance(action_id, int):
            return None
        settings = get_settings()
        try:
            result = await wait_for_action(context.user_id, action_id, settings.browser_wait_seconds)
            if result is None or result.status in ("queued", "running"):
                return None
            async with new_worker_session_context() as db:
                session = await BrowserService(db).get_session(context.user_id, result.session_id, context.browser_scope)
                await db.commit()
            return describe_action(result, session)
        except AppError:
            return None

    async def approval_summary(self, arguments, context) -> dict:
        try:
            async with new_worker_session_context() as db:
                service = BrowserService(db)
                existing = await service._repo.find_scoped_session(context.user_id, context.project_id, context.browser_scope)
                plan = service.plan(existing, arguments["steps"], agent=True)
                by_ref = {e["ref"]: e for e in existing.last_elements or []}
                lines = []
                for step in plan.redacted:
                    el = by_ref.get(step.get("ref"), {})
                    target = f" '{(el.get('text') or el.get('label') or el.get('name') or el.get('tag') or '')[:60]}'" if el else ""
                    lines.append(f"{step['action']}{target}" + (f" -> {step['text']}" if step.get("text") else ""))
                return {"page": existing.current_url, "sensitive": plan.categories, "steps": lines}
        except Exception:
            return arguments

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        context: ToolContext = args[0]
        settings = get_settings()
        try:
            async with new_worker_session_context() as db:
                service = BrowserService(db)
                session, plan = await self._plan(service, arguments, context)
                if plan.sensitive and not arguments.get("_approved"):
                    raise ToolExecutionError("This batch needs the user's approval and was not approved.")
                requested_by = "workflow" if context.browser_scope.startswith("wfrun:") else "agent"
                action = await service.submit(
                    context.user_id, session.id, arguments["steps"], requested_by,
                    confirmed=bool(arguments.get("_approved")), scope_key=context.browser_scope,
                )
                action_id = action.id
                await db.commit()
            await record_operation_reference({"browser_action_id": action_id})
            result = await wait_for_action(context.user_id, action_id, settings.browser_wait_seconds)
            if result is None:
                raise ToolExecutionError("The browser action disappeared.")
            async with new_worker_session_context() as db:
                session = await BrowserService(db).get_session(context.user_id, result.session_id, context.browser_scope)
                await db.commit()
            return describe_action(result, session)
        except AppError as exc:
            raise ToolExecutionError(exc.message) from exc
