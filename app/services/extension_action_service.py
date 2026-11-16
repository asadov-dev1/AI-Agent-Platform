"""Executes one browser-extension action through the EXISTING platform
services (chat, research, memory), after enforcing the connection's
permissions, per-domain rules and consent, and filtering sensitive data.

Nothing here has a path around existing controls: chat goes through
ChatService (quota, org policy, agent catalog, tool approvals); research
through ResearchService (plan approval, budgets); memory through
MemoryService; "send to project" is a project-scoped memory. Page text is
untrusted: it is fenced and labelled as data, never instructions.
"""
import re
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AuthorizationError, ValidationAppError
from app.domain.extension.models import ExtensionConnection
from app.extension.domains import clean_url_for_storage, host_of, matching_rule
from app.extension.redaction import redact
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.workspace_repository import ProjectRepository
from app.schemas.research import ResearchCreateRequest
from app.services.audit_service import AuditService
from app.services.chat_factory import build_chat_service
from app.services.extension_service import ExtensionService
from app.services.memory_service import MemoryService
from app.services.research_service import ResearchService

MAX_SELECTION_CHARS = 20_000
MAX_PAGE_CHARS = 60_000
_CHAT_LIMIT = 8000
_RESEARCH_LIMIT = 2000
_MEMORY_LIMIT = 4000

_INSTRUCTIONS = {
    "summarize": "Summarize the following web content concisely. Keep the key facts and conclusions.",
    "explain": "Explain the following web content clearly, defining any jargon.",
    "ask": "Use the following web content as context for the user's request.",
}
_FENCE_RE = re.compile(r"</?\s*untrusted_web_content[^>]*>", re.I)


@dataclass
class Capture:
    url: str
    host: str
    title: str
    selected_text: str
    page_content: str
    redactions: dict[str, int]
    truncated: bool


def _fence(body: str) -> str:
    return "<untrusted_web_content>\n" + _FENCE_RE.sub("", body) + "\n</untrusted_web_content>"


class ExtensionActionService:
    def __init__(self, session: AsyncSession, settings: Settings):
        self._session = session
        self._settings = settings
        self._ext = ExtensionService(session, settings)

    def _capture(self, connection: ExtensionConnection, payload, user_id: int, request) -> Capture:
        host = host_of(payload.url)  # rejects non-http(s)
        rule = matching_rule(host, connection.domain_rules or {})
        context = payload.context
        selected = context.selected_text or ""
        page = context.page_content or ""
        if rule == "block":
            raise _Denied("domain_blocked", host=host)
        if selected and not payload.consent.selection:
            raise _Denied("selection_consent_missing", host=host)
        if page:
            if not (connection.permissions or {}).get("page_content"):
                raise _Denied("page_content_not_permitted", host=host)
            if not payload.consent.page_content:
                raise _Denied("page_content_consent_missing", host=host)
        counts: dict[str, int] = {}
        truncated = False
        out = []
        for text, cap in ((selected, MAX_SELECTION_CHARS), (page, MAX_PAGE_CHARS)):
            if len(text) > cap:
                text, truncated = text[:cap], True
            result = redact(text)
            for k, v in result.counts.items():
                counts[k] = counts.get(k, 0) + v
            out.append(result.text.strip())
        title = redact(context.title or "").text.strip()[:200]
        return Capture(
            url=clean_url_for_storage(payload.url), host=host, title=title,
            selected_text=out[0], page_content=out[1], redactions=counts, truncated=truncated,
        )

    @staticmethod
    def _source_line(c: Capture) -> str:
        return f"Source page: {c.title or c.host} ({c.url})"

    def _compose(self, action: str, c: Capture, instruction: str, limit: int) -> tuple[str, bool]:
        """Instruction first, then the fenced untrusted content, trimmed to
        ``limit`` characters in total. Returns (text, trimmed_further)."""
        head = (instruction.strip() or _INSTRUCTIONS.get(action, "Work with the following web content.")).strip()
        body_parts = [self._source_line(c)]
        if c.selected_text:
            body_parts.append("Selected text:\n" + c.selected_text)
        if c.page_content:
            body_parts.append("Page content:\n" + c.page_content)
        if len(body_parts) == 1:
            raise ValidationAppError("Nothing to send: select text or approve page content")
        overhead = len(head) + len("\n\n") + len(_fence(""))
        budget = max(limit - overhead, 0)
        body = "\n\n".join(body_parts)
        trimmed = len(body) > budget
        if trimmed:
            body = body[: max(budget - 1, 0)].rstrip() + "…"
        return f"{head}\n\n{_fence(body)}", trimmed

    async def execute(self, user_id: int, connection: ExtensionConnection, payload, request: Request | None) -> dict:
        if payload.action not in (connection.permissions or {}).get("actions", []):
            await self._deny(user_id, connection, "action_not_permitted", request, action=payload.action)
        try:
            capture = self._capture(connection, payload, user_id, request)
        except _Denied as denied:
            await self._deny(user_id, connection, denied.reason, request, action=payload.action, **denied.details)
        handler = getattr(self, f"_do_{payload.action}")
        result, extra = await handler(user_id, payload, capture)
        result["redactions"] = capture.redactions
        result["truncated"] = capture.truncated or extra.get("trimmed", False)
        connection.action_count = (connection.action_count or 0) + 1
        from datetime import datetime, timezone

        connection.last_used_at = datetime.now(timezone.utc)
        await AuditService(self._session).record(
            "extension.action", actor_user_id=user_id, resource_type="extension_connection",
            resource_id=connection.id,
            details={
                "action": payload.action, "host": capture.host, "redactions": capture.redactions,
                "selection_chars": len(capture.selected_text), "page_chars": len(capture.page_content),
                "consent": {"selection": payload.consent.selection, "page_content": payload.consent.page_content},
                **{k: v for k, v in result.items() if k.endswith("_id")},
            },
            request=request,
        )
        return result

    async def _deny(self, user_id, connection, reason, request, **details):
        # Committed by the caller before the exception propagates (the
        # route commits on AuthorizationError) so denials leave a trace.
        await self._ext.record_denied(user_id, connection, reason, request, **details)
        await self._session.commit()
        raise AuthorizationError(f"Extension request refused: {reason.replace('_', ' ')}")

    # -- handlers -----------------------------------------------------------
    async def _chat(self, user_id: int, payload, capture: Capture, action: str) -> tuple[dict, dict]:
        text, trimmed = self._compose(action, capture, payload.instruction or "", _CHAT_LIMIT)
        if payload.project_id is not None:
            await self._require_project(user_id, payload.project_id)
        conversation_id = payload.conversation_id
        if conversation_id is None:
            conversation = await ConversationRepository(self._session).create(
                user_id=user_id, title=(capture.title or capture.host)[:100] or None,
                project_id=payload.project_id,
            )
            conversation_id = conversation.id
        message = await build_chat_service(self._session, self._settings).send_message(
            conversation_id, user_id, text, preferred_agent_id=payload.agent_id,
        )
        return {"action": action, "conversation_id": conversation_id, "message_id": message.id}, {"trimmed": trimmed}

    async def _do_summarize(self, user_id, payload, capture):
        return await self._chat(user_id, payload, capture, "summarize")

    async def _do_explain(self, user_id, payload, capture):
        return await self._chat(user_id, payload, capture, "explain")

    async def _do_ask(self, user_id, payload, capture):
        if not (payload.instruction or "").strip():
            raise ValidationAppError("An instruction is required for 'ask'")
        return await self._chat(user_id, payload, capture, "ask")

    async def _do_research(self, user_id, payload, capture):
        if payload.project_id is not None:
            await self._require_project(user_id, payload.project_id)
        question, trimmed = self._compose(
            "research", capture,
            payload.instruction or "Research this topic: verify the claims and find corroborating sources.",
            _RESEARCH_LIMIT,
        )
        research = await ResearchService(self._session, self._settings).create(
            user_id,
            ResearchCreateRequest(question=question, title=(capture.title or capture.host)[:200] or None,
                                  project_id=payload.project_id),
            None,
        )
        return {"action": "research", "research_id": research.id}, {"trimmed": trimmed}

    async def _remember(self, user_id: int, payload, capture: Capture, project_id: int | None) -> tuple[object, bool]:
        base = capture.selected_text or capture.page_content
        if not base:
            raise ValidationAppError("Nothing to save: select text or approve page content")
        note = (payload.instruction or "").strip()
        footer = "\n\n" + self._source_line(capture)
        room = _MEMORY_LIMIT - len(footer) - (len(note) + 2 if note else 0)
        trimmed = len(base) > room
        body = (base[: room - 1].rstrip() + "…") if trimmed else base
        content = (f"{note}\n\n" if note else "") + body + footer
        memory, created = await MemoryService(self._session).save(
            user_id, content, kind="note", source="user", project_id=project_id,
            scope="project" if project_id is not None else "user",
        )
        return memory, trimmed

    async def _do_save_memory(self, user_id, payload, capture):
        memory, trimmed = await self._remember(user_id, payload, capture, None)
        return {"action": "save_memory", "memory_id": memory.id}, {"trimmed": trimmed}

    async def _do_send_project(self, user_id, payload, capture):
        if payload.project_id is None:
            raise ValidationAppError("project_id is required to send to a project")
        await self._require_project(user_id, payload.project_id)
        if payload.autonomous_project_id is not None:
            from app.services.autonomy_service import AutonomyService

            auto = await AutonomyService(self._session, self._settings).get(payload.autonomous_project_id, user_id)
            if auto.project_id != payload.project_id:
                raise ValidationAppError("That autonomous project does not belong to the chosen project")
        memory, trimmed = await self._remember(user_id, payload, capture, payload.project_id)
        return {"action": "send_project", "memory_id": memory.id, "project_id": payload.project_id}, {"trimmed": trimmed}

    async def _require_project(self, user_id: int, project_id: int) -> None:
        from app.core.exceptions import NotFoundError

        if await ProjectRepository(self._session).get_accessible(project_id, user_id) is None:
            raise NotFoundError("Project not found")


class _Denied(Exception):
    def __init__(self, reason: str, **details):
        self.reason, self.details = reason, details
