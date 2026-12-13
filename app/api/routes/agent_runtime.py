"""Model access for the terminal coding agent (``aiagent code``).

The terminal client runs the agent loop on the user's machine and executes
its tools LOCALLY (read/edit files, run commands), each one approved by the
user. Only model calls come here, so they get the platform's guarantees:
authentication (session or API key with ``runtime:write``), quota,
the Super Admin model allow-list and providers, fallback, per-model usage
metering and a rate limit. No server-side tool is executed and no file
content is stored: messages pass through to the provider and are not
persisted (usage rows record token counts only).

``/stream`` is the same call as Server-Sent Events: ``segment`` (a new
answer attempt begins; discard text from an attempt that failed over),
``delta`` (answer text), then exactly one ``done`` (the full response, as
``/complete`` returns it) or ``error``. Closing the connection cancels the
provider call. ``GET /status`` reports the models, providers and quota the
terminal agent may use.
"""
import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.exceptions import AppError, ValidationAppError
from app.core.logging import get_logger
from app.database.session import get_db_session
from app.domain.users.models import User
from app.services.audit_service import AuditService
from app.services.provider_settings_service import ProviderSettingsService, load_effective_preferences
from app.services.quota_service import QuotaService
from app.services.usage_service import UsageService

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/agent-runtime", tags=["agent-runtime"])

MAX_MESSAGES = 400
MAX_TOTAL_CHARS = 1_500_000
_TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class RuntimeMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(default="", max_length=400_000)
    tool_calls: list[dict[str, Any]] | None = Field(default=None, max_length=32)
    tool_call_id: str | None = Field(default=None, max_length=128)


class RuntimeTool(BaseModel):
    type: Literal["function"] = "function"
    function: dict[str, Any]

    @field_validator("function")
    @classmethod
    def _check(cls, v: dict) -> dict:
        if not isinstance(v.get("name"), str) or not _TOOL_NAME.match(v["name"]):
            raise ValueError("invalid tool name")
        if not isinstance(v.get("parameters", {}), dict):
            raise ValueError("parameters must be an object")
        if len(json.dumps(v)) > 20_000:
            raise ValueError("tool schema too large")
        return v


class CompleteRequest(BaseModel):
    messages: list[RuntimeMessage] = Field(min_length=1, max_length=MAX_MESSAGES)
    tools: list[RuntimeTool] = Field(default_factory=list, max_length=64)
    model: str | None = Field(default=None, max_length=160)
    temperature: float | None = Field(default=None, ge=0, le=2)
    session_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class RuntimeToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class CompleteResponse(BaseModel):
    model: str
    content: str
    tool_calls: list[RuntimeToolCall]
    usage: dict[str, int]


async def _prepare(body: CompleteRequest, user: User, session: AsyncSession):
    settings = get_settings()
    if sum(len(m.content) for m in body.messages) > MAX_TOTAL_CHARS:
        raise ValidationAppError("Conversation too large; start a new session or compact it")
    await QuotaService(session, settings).ensure_within_quota(user.id)
    prefs = await load_effective_preferences(session, settings, user.id)
    router_ = ModelRouter(settings)
    model = body.model or prefs.default_model or router_.default_model
    if not router_.is_allowed_model(model):
        raise ValidationAppError(f"Model not permitted: {model}")
    llm = FallbackLLMClient(OpenRouterClient(settings), settings, fallback_override=prefs.fallback_models)
    return model, llm, [m.model_dump(exclude_none=True) for m in body.messages]


async def _call(llm: FallbackLLMClient, body: CompleteRequest, messages: list, model: str, on_text=None):
    if body.tools:
        response, usage = await llm.complete_with_tools(
            messages, [t.model_dump() for t in body.tools], temperature=body.temperature, model=model, on_text=on_text
        )
        return response.content, response.tool_calls, usage
    content, usage = await llm.complete(messages, temperature=body.temperature, model=model, on_text=on_text)
    return content, [], usage


async def _finish(session: AsyncSession, user: User, body: CompleteRequest, llm: FallbackLLMClient,
                  model: str, content: str | None, calls: list, usage, request: Request | None) -> CompleteResponse:
    # The model that actually answered (after any fallback) is reported.
    served = next(reversed(llm.usage_by_model), model) if llm.usage_by_model else model
    await UsageService(session).record_usage(
        user.id, None, None, model, "terminal_agent",
        usage.input_tokens, usage.output_tokens, usage.total_tokens,
        usage_by_model=llm.usage_by_model,
        source={"type": "terminal_agent", "id": body.session_id or ""},
    )
    await AuditService(session).record(
        "terminal_agent.model_call", actor_user_id=user.id, resource_type="terminal_session",
        resource_id=body.session_id or None, request=request,
        details={"model": served, "tool_calls": len(calls), "total_tokens": usage.total_tokens,
                 "fallbacks": llm.fallback_count},
    )
    await session.commit()
    return CompleteResponse(
        model=served, content=content or "",
        tool_calls=[RuntimeToolCall(id=c.id, name=c.tool_id, arguments=c.arguments) for c in calls],
        usage={"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens, "total_tokens": usage.total_tokens},
    )


@router.post("/complete", response_model=CompleteResponse)
async def complete(
    body: CompleteRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("agent_runtime", 60)),
) -> CompleteResponse:
    model, llm, messages = await _prepare(body, user, session)
    content, calls, usage = await _call(llm, body, messages, model)
    return await _finish(session, user, body, llm, model, content, calls, usage, request)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


class _QueueText:
    def __init__(self, queue: asyncio.Queue):
        self._q = queue

    async def begin(self) -> None:
        await self._q.put(("segment", {}))

    async def delta(self, text: str) -> None:
        await self._q.put(("delta", {"text": text}))

    async def end(self) -> None:
        return None


@router.post("/stream")
async def stream(
    body: CompleteRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("agent_runtime", 60)),
) -> StreamingResponse:
    # Validation, quota and the allow-list fail as normal HTTP errors,
    # before the stream starts.
    model, llm, messages = await _prepare(body, user, session)
    queue: asyncio.Queue = asyncio.Queue()

    async def worker() -> None:
        try:
            content, calls, usage = await _call(llm, body, messages, model, on_text=_QueueText(queue))
            result = await _finish(session, user, body, llm, model, content, calls, usage, request)
            await queue.put(("done", result.model_dump()))
        except asyncio.CancelledError:
            raise
        except AppError as exc:
            await queue.put(("error", {"code": exc.error_code, "message": exc.message}))
        except Exception:  # noqa: BLE001 - never leak internals into the stream
            logger.exception("terminal_agent_stream_failed")
            await queue.put(("error", {"code": "internal_error", "message": "The model call failed"}))

    async def events() -> AsyncIterator[str]:
        task = asyncio.create_task(worker())
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event, data)
                if event in ("done", "error"):
                    return
        finally:
            if not task.done():
                task.cancel()  # client went away: stop the provider call

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/status")
async def runtime_status(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    settings = get_settings()
    prefs = await load_effective_preferences(session, settings, user.id)
    overview = ProviderSettingsService(session, settings).overview()
    quota = await QuotaService(session, settings).get_status(user.id)
    return {
        "default_model": prefs.default_model or ModelRouter(settings).default_model,
        "fallback_models": list(prefs.fallback_models or []),
        "models": [{"model_id": m["model_id"], "provider": m.get("provider"), "available": m.get("available"),
                    "circuit_state": m.get("circuit_state"), "latency_ms": m.get("latency_ms")}
                   for m in overview.get("models", [])],
        "providers": [{"id": p["provider_id"], "name": p["display_name"], "configured": p["configured"],
                       "available": p["available"], "state": p["circuit_state"]} for p in overview.get("providers", [])],
        "quota": {"monthly_token_limit": quota.monthly_token_limit, "monthly_tokens_used": quota.monthly_tokens_used,
                  "daily_message_limit": quota.daily_message_limit, "daily_messages_used": quota.daily_messages_used},
    }
