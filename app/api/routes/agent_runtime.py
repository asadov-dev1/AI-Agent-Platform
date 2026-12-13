"""Model access for the terminal coding agent (``aiagent code``).

The terminal client runs the agent loop on the user's machine and executes
its tools LOCALLY (read/edit files, run commands), each one approved by the
user. Only model calls come here, so they get the platform's guarantees:
authentication (session or API key with ``runtime:write``), quota,
the Super Admin model allow-list and providers, fallback, per-model usage
metering and a rate limit. No server-side tool is executed and no file
content is stored: messages pass through to the provider and are not
persisted (usage rows record token counts only).
"""
import json
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.services.provider_settings_service import load_effective_preferences
from app.services.quota_service import QuotaService
from app.services.usage_service import UsageService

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


@router.post("/complete", response_model=CompleteResponse)
async def complete(
    body: CompleteRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("agent_runtime", 60)),
) -> CompleteResponse:
    settings = get_settings()
    if sum(len(m.content) for m in body.messages) > MAX_TOTAL_CHARS:
        raise ValidationAppError("Conversation too large; start a new session or compact it")
    await QuotaService(session, settings).ensure_within_quota(user.id)

    prefs = await load_effective_preferences(session, settings, user.id)
    router_ = ModelRouter(settings)
    model = body.model or prefs.default_model or router_.default_model
    if not router_.is_allowed_model(model):
        raise ValidationAppError(f"Model not permitted: {model}")

    messages = [m.model_dump(exclude_none=True) for m in body.messages]
    llm = FallbackLLMClient(OpenRouterClient(settings), settings, fallback_override=prefs.fallback_models)
    if body.tools:
        response, usage = await llm.complete_with_tools(
            messages, [t.model_dump() for t in body.tools], temperature=body.temperature, model=model
        )
        content, calls = response.content, response.tool_calls
    else:
        content, usage = await llm.complete(messages, temperature=body.temperature, model=model)
        calls = []

    await UsageService(session).record_usage(
        user.id, None, None, model, "terminal_agent",
        usage.input_tokens, usage.output_tokens, usage.total_tokens,
        usage_by_model=llm.usage_by_model,
        source={"type": "terminal_agent", "id": body.session_id or ""},
    )
    await session.commit()
    return CompleteResponse(
        model=model, content=content or "",
        tool_calls=[RuntimeToolCall(id=c.id, name=c.tool_id, arguments=c.arguments) for c in calls],
        usage={"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens, "total_tokens": usage.total_tokens},
    )
