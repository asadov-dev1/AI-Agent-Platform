"""Asynchronous client for the AI Agent Platform public API (v1).

Same surface and retry semantics as :class:`aiagent_platform.Client`, with
``async``/``await`` methods built on ``httpx.AsyncClient``::

    async with AsyncClient(api_key=...) as client:
        reply = await client.conversations.chat(conv_id, "Hello")
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from collections.abc import AsyncIterator
from typing import Any, BinaryIO

import httpx

from .client import (
    DEFAULT_BASE_URL, USER_AGENT, _IDEMPOTENT, _RETRY_STATUSES, _json_or_text, _retry_after, _to_error,
)
from .errors import ConnectionFailed
from .types import (
    Agent, Conversation, Execution, ExecutionEvent, File, Goal, Me, Message, StreamEvent,
    Workflow, WorkflowRun,
)

_TERMINAL_RUN = frozenset({"completed", "failed", "cancelled"})



def _idem(key: str | None) -> dict[str, str] | None:
    """Idempotency-Key header: a retried send/run returns the first result."""
    return {"Idempotency-Key": key} if key else None

class _AsyncResource:
    def __init__(self, client: "AsyncClient"):
        self._c = client


class AsyncClient:
    """``AsyncClient(api_key=...)``; see :class:`Client` for retry rules."""

    def __init__(self, api_key: str | None = None, *, base_url: str | None = None,
                 timeout: float = 30.0, max_retries: int = 2,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.api_key = api_key or os.environ.get("AIAGENT_API_KEY")
        if not self.api_key:
            raise ValueError("An API key is required (argument or AIAGENT_API_KEY)")
        self.base_url = (base_url or os.environ.get("AIAGENT_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.max_retries = max_retries
        self._http = httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout, transport=transport, follow_redirects=False,
            headers={"Authorization": f"Bearer {self.api_key}", "User-Agent": USER_AGENT,
                     "Accept": "application/json"},
        )
        self.catalog = AsyncCatalog(self)
        self.agents = AsyncAgents(self)
        self.conversations = AsyncConversations(self)
        self.executions = AsyncExecutions(self)
        self.workflows = AsyncWorkflows(self)
        self.goals = AsyncGoals(self)
        self.files = AsyncFiles(self)
        self.usage = AsyncUsage(self)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                      json_body: Any = None, files: Any = None, headers: dict[str, str] | None = None,
                      raw: bool = False) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            try:
                response = await self._http.request(
                    method, path, params=params, json=json_body, files=files, headers=headers
                )
            except httpx.HTTPError as exc:
                if method in _IDEMPOTENT and attempt < self.max_retries:
                    await self._sleep(attempt, None)
                    attempt += 1
                    continue
                raise ConnectionFailed(f"{type(exc).__name__}: {exc}") from exc
            retry = (response.status_code == 429) or (
                response.status_code in _RETRY_STATUSES and method in _IDEMPOTENT
            )
            if retry and attempt < self.max_retries:
                await self._sleep(attempt, _retry_after(response))
                attempt += 1
                continue
            if response.is_success:
                if raw:
                    return response
                return None if response.status_code == 204 or not response.content else response.json()
            raise _to_error(response)

    @staticmethod
    async def _sleep(attempt: int, retry_after: float | None) -> None:
        delay = retry_after if retry_after is not None else min(8.0, 0.5 * (2 ** attempt))
        await asyncio.sleep(min(60.0, delay) * (1 + random.random() * 0.1))

    async def stream_sse(self, path: str, *, params: dict[str, Any] | None = None,
                         last_event_id: str | None = None) -> AsyncIterator[StreamEvent]:
        headers = {"Accept": "text/event-stream"}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            async with self._http.stream("GET", path, params=params, headers=headers,
                                         timeout=httpx.Timeout(10.0, read=150.0)) as response:
                if not response.is_success:
                    await response.aread()
                    raise _to_error(response)
                event, data, event_id = "message", [], None
                async for line in response.aiter_lines():
                    if line == "":
                        if data:
                            yield StreamEvent(event, _json_or_text("\n".join(data)), event_id)
                        event, data = "message", []
                    elif line.startswith(":"):
                        continue
                    else:
                        name, _, value = line.partition(":")
                        value = value[1:] if value.startswith(" ") else value
                        if name == "event":
                            event = value
                        elif name == "data":
                            data.append(value)
                        elif name == "id":
                            event_id = value
        except httpx.HTTPError as exc:
            raise ConnectionFailed(f"{type(exc).__name__}: {exc}") from exc

    async def me(self) -> Me:
        return Me.from_dict(await self.request("GET", "/api/v1/public/me"))


class AsyncCatalog(_AsyncResource):
    async def models(self) -> list[dict[str, Any]]:
        return await self._c.request("GET", "/api/v1/models")

    async def tools(self) -> list[dict[str, Any]]:
        return await self._c.request("GET", "/api/v1/tools")


class AsyncAgents(_AsyncResource):
    async def list(self) -> list[Agent]:
        return [Agent.from_dict(a) for a in await self._c.request("GET", "/api/v1/agents")]


class AsyncConversations(_AsyncResource):
    async def create(self, title: str | None = None, *, project_id: int | None = None) -> Conversation:
        return Conversation.from_dict(await self._c.request(
            "POST", "/api/v1/conversations", params={"project_id": project_id}, json_body={"title": title}))

    async def list(self, *, before_id: int | None = None, limit: int = 50,
                   project_id: int | None = None) -> list[Conversation]:
        rows = await self._c.request("GET", "/api/v1/conversations",
                                     params={"before_id": before_id, "limit": limit, "project_id": project_id})
        return [Conversation.from_dict(r) for r in rows]

    async def messages(self, conversation_id: int, *, after_id: int = 0, limit: int = 50) -> list[Message]:
        rows = await self._c.request("GET", f"/api/v1/conversations/{conversation_id}/messages",
                                     params={"after_id": after_id, "limit": limit})
        return [Message.from_dict(r) for r in rows]

    async def send(self, conversation_id: int, content: str, *, model: str | None = None,
                   agent_id: str | None = None, file_ids: list[int] | None = None,
                   idempotency_key: str | None = None) -> Message:
        body: dict[str, Any] = {"content": content}
        if model:
            body["preferred_model"] = model
        if agent_id:
            body["preferred_agent_id"] = agent_id
        if file_ids:
            body["file_ids"] = file_ids
        return Message.from_dict(await self._c.request(
            "POST", f"/api/v1/conversations/{conversation_id}/messages", json_body=body,
            headers=_idem(idempotency_key)))

    async def wait(self, conversation_id: int, message_id: int, *, timeout: float = 300.0,
                   poll_interval: float = 1.0) -> Message:
        deadline = time.monotonic() + timeout
        while True:
            found = await self.messages(conversation_id, after_id=message_id - 1, limit=1)
            if found and found[0].id == message_id and found[0].done:
                return found[0]
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Reply {message_id} did not finish within {timeout}s")
            await asyncio.sleep(poll_interval)

    async def chat(self, conversation_id: int, content: str, *, timeout: float = 300.0, **kw: Any) -> Message:
        pending = await self.send(conversation_id, content, **kw)
        return await self.wait(conversation_id, pending.id, timeout=timeout)

    def stream(self, conversation_id: int, *, cursor: str | None = None) -> AsyncIterator[StreamEvent]:
        return self._c.stream_sse(f"/api/v1/conversations/{conversation_id}/messages/stream",
                                  params={"cursor": cursor})

    async def chat_stream(self, conversation_id: int, content: str, **kw: Any) -> AsyncIterator[StreamEvent]:
        """Sends a message and yields stream events until its reply finishes."""
        stream = self.stream(conversation_id)
        try:
            first = await anext(stream, None)  # stream_ready: the subscription exists before we send
            pending = await self.send(conversation_id, content, **kw)
            if first is not None:
                yield first
            async for event in stream:
                yield event
                if event.event == "message_update" and event.data.get("id") == pending.id \
                        and event.data.get("status") in ("completed", "failed"):
                    return
        finally:
            await stream.aclose()


class AsyncExecutions(_AsyncResource):
    async def list(self, *, conversation_id: int | None = None, before_id: int | None = None,
                   limit: int = 50) -> list[Execution]:
        rows = await self._c.request("GET", "/api/v1/executions", params={
            "conversation_id": conversation_id, "before_id": before_id, "limit": limit})
        return [Execution.from_dict(r) for r in rows]

    async def get(self, execution_id: int) -> Execution:
        return Execution.from_dict(await self._c.request("GET", f"/api/v1/executions/{execution_id}"))

    async def events(self, execution_id: int, *, after_sequence: int = 0, limit: int = 200) -> list[ExecutionEvent]:
        rows = await self._c.request("GET", f"/api/v1/executions/{execution_id}/events",
                                     params={"after_sequence": after_sequence, "limit": limit})
        return [ExecutionEvent.from_dict(r) for r in rows]

    async def cancel(self, execution_id: int) -> Execution:
        return Execution.from_dict(await self._c.request("POST", f"/api/v1/executions/{execution_id}/cancel"))


class AsyncWorkflows(_AsyncResource):
    async def list(self, *, before_id: int | None = None, limit: int | None = None) -> list[Workflow]:
        """One page, newest first. Pass the last id as ``before_id`` for the next page
        (``limit`` defaults to the server's, max 100)."""
        rows = await self._c.request("GET", "/api/v1/workflows", params={"before_id": before_id, "limit": limit})
        return [Workflow.from_dict(w) for w in rows]

    async def get(self, workflow_id: int) -> Workflow:
        return Workflow.from_dict(await self._c.request("GET", f"/api/v1/workflows/{workflow_id}"))

    async def run(self, workflow_id: int, input: str = "", *, idempotency_key: str | None = None) -> WorkflowRun:
        return WorkflowRun.from_dict(await self._c.request(
            "POST", f"/api/v1/workflows/{workflow_id}/runs", json_body={"input": input},
            headers=_idem(idempotency_key)))

    async def get_run(self, run_id: int) -> WorkflowRun:
        return WorkflowRun.from_dict(await self._c.request("GET", f"/api/v1/workflow-runs/{run_id}"))

    async def list_runs(self, *, workflow_id: int | None = None, trigger: str | None = None,
                   before_id: int | None = None, limit: int | None = None) -> list[WorkflowRun]:
        """One page of runs, newest first. ``trigger`` is ``manual``, ``schedule`` or ``goal``."""
        rows = await self._c.request("GET", "/api/v1/workflow-runs", params={
            "workflow_id": workflow_id, "trigger": trigger, "before_id": before_id, "limit": limit})
        return [WorkflowRun.from_dict(r) for r in rows]

    async def cancel_run(self, run_id: int) -> WorkflowRun:
        return WorkflowRun.from_dict(await self._c.request("POST", f"/api/v1/workflow-runs/{run_id}/cancel"))

    async def run_goal(self, goal: str, *, project_id: int | None = None, budget: dict[str, Any] | None = None,
                       require_plan_approval: bool | None = None, critic_model: str | None = None,
                       verify_output: bool | None = None, idempotency_key: str | None = None) -> WorkflowRun:
        """Starts an autonomous, planned, budget-limited run for a goal."""
        body: dict[str, Any] = {"goal": goal}
        if project_id:
            body["project_id"] = project_id
        if budget:
            body["budget"] = budget
        for name, value in (("require_plan_approval", require_plan_approval),
                            ("critic_model", critic_model), ("verify_output", verify_output)):
            if value is not None:
                body[name] = value
        return WorkflowRun.from_dict(await self._c.request("POST", "/api/v1/workflow-runs/goal", json_body=body,
                                                     headers=_idem(idempotency_key)))

    async def wait_for_run(self, run_id: int, *, timeout: float = 900.0, poll_interval: float = 2.0) -> WorkflowRun:
        deadline = time.monotonic() + timeout
        while True:
            run = await self.get_run(run_id)
            if run.status in _TERMINAL_RUN:
                return run
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Run {run_id} still {run.status} after {timeout}s")
            await asyncio.sleep(poll_interval)


class AsyncGoals(_AsyncResource):
    async def list(self, *, before_id: int | None = None, limit: int | None = None) -> list[Goal]:
        """One page, newest first; pass the last id as ``before_id`` for the next page."""
        rows = await self._c.request("GET", "/api/v1/proactive/goals", params={"before_id": before_id, "limit": limit})
        return [Goal.from_dict(g) for g in rows]

    async def get(self, goal_id: int) -> Goal:
        return Goal.from_dict(await self._c.request("GET", f"/api/v1/proactive/goals/{goal_id}"))

    async def create(self, title: str, *, description: str = "", run_prompt: str | None = None,
                     importance: int = 3, deadline_at: str | None = None,
                     interval_minutes: int | None = None,
                     milestones: list[dict[str, Any]] | None = None) -> Goal:
        body = {"title": title, "description": description, "run_prompt": run_prompt,
                "importance": importance, "deadline_at": deadline_at, "interval_minutes": interval_minutes,
                "milestones": milestones}
        return Goal.from_dict(await self._c.request(
            "POST", "/api/v1/proactive/goals", json_body={k: v for k, v in body.items() if v is not None}))

    async def action(self, goal_id: int, action: str) -> Goal:
        return Goal.from_dict(await self._c.request("POST", f"/api/v1/proactive/goals/{goal_id}/{action}"))


class AsyncFiles(_AsyncResource):
    async def list(self, project_id: int, *, before_id: int | None = None, limit: int = 50) -> list[File]:
        rows = await self._c.request("GET", f"/api/v1/projects/{project_id}/files",
                                     params={"before_id": before_id, "limit": limit})
        return [File.from_dict(r) for r in rows]

    async def upload(self, project_id: int, source: str | os.PathLike[str] | BinaryIO | bytes, *,
                     filename: str | None = None, content_type: str = "application/octet-stream",
                     idempotency_key: str | None = None) -> File:
        """Uploads a file (path, binary handle or bytes). The body is read into
        memory first so a retried request resends identical content."""
        if isinstance(source, bytes):
            content, name = source, filename or "upload"
        elif hasattr(source, "read"):
            content, name = source.read(), filename or "upload"
        else:
            with open(source, "rb") as fh:
                content = fh.read()
            name = filename or os.path.basename(os.fspath(source))
        return File.from_dict(await self._c.request(
            "POST", f"/api/v1/projects/{project_id}/files",
            files={"file": (name, content, content_type)},
            headers={"Idempotency-Key": idempotency_key} if idempotency_key else None))

    async def get(self, file_id: int) -> File:
        return File.from_dict(await self._c.request("GET", f"/api/v1/files/{file_id}"))

    async def text(self, file_id: int) -> dict[str, Any]:
        return await self._c.request("GET", f"/api/v1/files/{file_id}/text")

    async def download(self, file_id: int) -> bytes:
        return (await self._c.request("GET", f"/api/v1/files/{file_id}/content", raw=True)).content

    async def delete(self, file_id: int) -> None:
        await self._c.request("DELETE", f"/api/v1/files/{file_id}")


class AsyncUsage(_AsyncResource):
    async def summary(self) -> dict[str, Any]:
        return await self._c.request("GET", "/api/v1/usage/summary")

    async def quota(self) -> dict[str, Any]:
        return await self._c.request("GET", "/api/v1/usage/quota")
