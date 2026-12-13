"""Synchronous client for the AI Agent Platform public API (v1)."""
from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Iterator
from typing import Any, BinaryIO

import httpx

from .errors import ConnectionFailed, error_for
from .types import (
    Agent, Conversation, Execution, ExecutionEvent, File, Goal, Me, Message, StreamEvent,
    Workflow, WorkflowRun,
)

DEFAULT_BASE_URL = "http://localhost:8000"
USER_AGENT = "aiagent-platform-python/1.2.0"
_RETRY_STATUSES = frozenset({502, 503, 504})
_IDEMPOTENT = frozenset({"GET", "HEAD", "DELETE", "PUT"})



def _idem(key: str | None) -> dict[str, str] | None:
    """Idempotency-Key header: a retried send/run returns the first result."""
    return {"Idempotency-Key": key} if key else None

class _Resource:
    def __init__(self, client: "Client"):
        self._c = client


class Client:
    """``Client(api_key=...)``; the key and URL default to the
    ``AIAGENT_API_KEY`` / ``AIAGENT_BASE_URL`` environment variables.

    Retries: HTTP 429 is retried after the server's ``Retry-After`` (the
    request was rejected before running, so this is always safe); 502/503/504
    and connection errors are retried only for idempotent methods, with
    jittered exponential backoff. ``max_retries=0`` disables retrying.
    """

    def __init__(self, api_key: str | None = None, *, base_url: str | None = None,
                 timeout: float = 30.0, max_retries: int = 2,
                 transport: httpx.BaseTransport | None = None):
        self.api_key = api_key or os.environ.get("AIAGENT_API_KEY")
        if not self.api_key:
            raise ValueError("An API key is required (argument or AIAGENT_API_KEY)")
        self.base_url = (base_url or os.environ.get("AIAGENT_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.max_retries = max_retries
        self._http = httpx.Client(
            base_url=self.base_url, timeout=timeout, transport=transport, follow_redirects=False,
            headers={"Authorization": f"Bearer {self.api_key}", "User-Agent": USER_AGENT,
                     "Accept": "application/json"},
        )
        self.catalog = Catalog(self)
        self.agents = Agents(self)
        self.conversations = Conversations(self)
        self.executions = Executions(self)
        self.workflows = Workflows(self)
        self.goals = Goals(self)
        self.files = Files(self)
        self.usage = Usage(self)

    # -- lifecycle ------------------------------------------------------------------------
    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- transport ------------------------------------------------------------------------
    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                json_body: Any = None, files: Any = None, headers: dict[str, str] | None = None,
                raw: bool = False) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            try:
                response = self._http.request(
                    method, path, params=params, json=json_body, files=files, headers=headers
                )
            except httpx.HTTPError as exc:
                if method in _IDEMPOTENT and attempt < self.max_retries:
                    self._sleep(attempt, None)
                    attempt += 1
                    continue
                raise ConnectionFailed(f"{type(exc).__name__}: {exc}") from exc
            retry = (response.status_code == 429) or (
                response.status_code in _RETRY_STATUSES and method in _IDEMPOTENT
            )
            if retry and attempt < self.max_retries:
                self._sleep(attempt, _retry_after(response))
                attempt += 1
                continue
            if response.is_success:
                if raw:
                    return response
                return None if response.status_code == 204 or not response.content else response.json()
            raise _to_error(response)

    @staticmethod
    def _sleep(attempt: int, retry_after: float | None) -> None:
        delay = retry_after if retry_after is not None else min(8.0, 0.5 * (2 ** attempt))
        time.sleep(min(60.0, delay) * (1 + random.random() * 0.1))

    def post_sse(self, path: str, json_body: Any, *, read_timeout: float = 330.0) -> Iterator[StreamEvent]:
        """POST, then yield the Server-Sent Events of the response. Not
        retried here: the caller knows whether a retry is safe. Closing the
        generator closes the connection (the server cancels the call)."""
        try:
            with self._http.stream("POST", path, json=json_body, headers={"Accept": "text/event-stream"},
                                   timeout=httpx.Timeout(15.0, read=read_timeout)) as response:
                if not response.is_success:
                    response.read()
                    raise _to_error(response)
                event, data = "message", []
                for line in response.iter_lines():
                    if line == "":
                        if data:
                            yield StreamEvent(event, _json_or_text("\n".join(data)), None)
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
        except httpx.HTTPError as exc:
            raise ConnectionFailed(f"{type(exc).__name__}: {exc}") from exc

    def stream_sse(self, path: str, *, params: dict[str, Any] | None = None,
                   last_event_id: str | None = None) -> Iterator[StreamEvent]:
        """Yields Server-Sent Events until the server ends the stream."""
        headers = {"Accept": "text/event-stream"}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            with self._http.stream("GET", path, params=params, headers=headers,
                                   timeout=httpx.Timeout(10.0, read=150.0)) as response:
                if not response.is_success:
                    response.read()
                    raise _to_error(response)
                event, data, event_id = "message", [], None
                for line in response.iter_lines():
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

    # -- introspection --------------------------------------------------------------------
    def me(self) -> Me:
        """The key's owner and granted scopes."""
        return Me.from_dict(self.request("GET", "/api/v1/public/me"))


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def _json_or_text(value: str) -> Any:
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except ValueError:
        return {"text": value}


def _to_error(response: httpx.Response):
    code, message = "http_error", response.reason_phrase or "Request failed"
    try:
        body = response.json()
        if isinstance(body, dict):
            code = str(body.get("error") or code)
            detail = body.get("message") or body.get("detail")
            message = detail if isinstance(detail, str) else json.dumps(detail, separators=(",", ":")) if detail else message
    except ValueError:
        pass
    return error_for(response.status_code, code, message, retry_after=_retry_after(response),
                     request_id=response.headers.get("X-Request-ID"))


# --- resources --------------------------------------------------------------------------------
class Catalog(_Resource):
    def models(self) -> list[dict[str, Any]]:
        return self._c.request("GET", "/api/v1/models")

    def tools(self) -> list[dict[str, Any]]:
        return self._c.request("GET", "/api/v1/tools")


class Agents(_Resource):
    def list(self) -> list[Agent]:
        return [Agent.from_dict(a) for a in self._c.request("GET", "/api/v1/agents")]


class Conversations(_Resource):
    def create(self, title: str | None = None, *, project_id: int | None = None) -> Conversation:
        return Conversation.from_dict(self._c.request(
            "POST", "/api/v1/conversations", params={"project_id": project_id}, json_body={"title": title}))

    def list(self, *, before_id: int | None = None, limit: int = 50, project_id: int | None = None) -> list[Conversation]:
        rows = self._c.request("GET", "/api/v1/conversations",
                               params={"before_id": before_id, "limit": limit, "project_id": project_id})
        return [Conversation.from_dict(r) for r in rows]

    def messages(self, conversation_id: int, *, after_id: int = 0, limit: int = 50) -> list[Message]:
        rows = self._c.request("GET", f"/api/v1/conversations/{conversation_id}/messages",
                               params={"after_id": after_id, "limit": limit})
        return [Message.from_dict(r) for r in rows]

    def send(self, conversation_id: int, content: str, *, model: str | None = None,
             agent_id: str | None = None, file_ids: list[int] | None = None,
             idempotency_key: str | None = None) -> Message:
        """Queues a message. Returns the PENDING assistant reply (HTTP 202);
        use ``wait`` / ``chat`` / ``stream`` to get its content."""
        body: dict[str, Any] = {"content": content}
        if model:
            body["preferred_model"] = model
        if agent_id:
            body["preferred_agent_id"] = agent_id
        if file_ids:
            body["file_ids"] = file_ids
        return Message.from_dict(self._c.request(
            "POST", f"/api/v1/conversations/{conversation_id}/messages", json_body=body,
            headers=_idem(idempotency_key)))

    def wait(self, conversation_id: int, message_id: int, *, timeout: float = 300.0,
             poll_interval: float = 1.0) -> Message:
        """Polls until the reply is completed or failed (a failed reply is
        returned, not raised; check ``.status``)."""
        deadline = time.monotonic() + timeout
        while True:
            found = self.messages(conversation_id, after_id=message_id - 1, limit=1)
            if found and found[0].id == message_id and found[0].done:
                return found[0]
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Reply {message_id} did not finish within {timeout}s")
            time.sleep(poll_interval)

    def chat(self, conversation_id: int, content: str, *, timeout: float = 300.0, **kw: Any) -> Message:
        """``send`` then ``wait``: returns the finished assistant reply."""
        pending = self.send(conversation_id, content, **kw)
        return self.wait(conversation_id, pending.id, timeout=timeout)

    def stream(self, conversation_id: int, *, cursor: str | None = None) -> Iterator[StreamEvent]:
        """Live events for a conversation (``message_update`` and execution
        progress). Pass the last event's ``id`` as ``cursor`` to resume."""
        return self._c.stream_sse(f"/api/v1/conversations/{conversation_id}/messages/stream",
                                  params={"cursor": cursor})

    def chat_stream(self, conversation_id: int, content: str, **kw: Any) -> Iterator[StreamEvent]:
        """Sends a message and yields stream events until its reply finishes."""
        stream = self.stream(conversation_id)
        first = next(stream, None)  # stream_ready: the subscription exists before we send
        pending = self.send(conversation_id, content, **kw)
        if first is not None:
            yield first
        for event in stream:
            yield event
            if event.event == "message_update" and event.data.get("id") == pending.id \
                    and event.data.get("status") in ("completed", "failed"):
                return


class Executions(_Resource):
    def list(self, *, conversation_id: int | None = None, before_id: int | None = None,
             limit: int = 50) -> list[Execution]:
        rows = self._c.request("GET", "/api/v1/executions", params={
            "conversation_id": conversation_id, "before_id": before_id, "limit": limit})
        return [Execution.from_dict(r) for r in rows]

    def get(self, execution_id: int) -> Execution:
        return Execution.from_dict(self._c.request("GET", f"/api/v1/executions/{execution_id}"))

    def events(self, execution_id: int, *, after_sequence: int = 0, limit: int = 200) -> list[ExecutionEvent]:
        rows = self._c.request("GET", f"/api/v1/executions/{execution_id}/events",
                               params={"after_sequence": after_sequence, "limit": limit})
        return [ExecutionEvent.from_dict(r) for r in rows]

    def cancel(self, execution_id: int) -> Execution:
        return Execution.from_dict(self._c.request("POST", f"/api/v1/executions/{execution_id}/cancel"))


class Workflows(_Resource):
    def list(self, *, before_id: int | None = None, limit: int | None = None) -> list[Workflow]:
        """One page, newest first. Pass the last id as ``before_id`` for the next page
        (``limit`` defaults to the server's, max 100)."""
        rows = self._c.request("GET", "/api/v1/workflows", params={"before_id": before_id, "limit": limit})
        return [Workflow.from_dict(w) for w in rows]

    def get(self, workflow_id: int) -> Workflow:
        return Workflow.from_dict(self._c.request("GET", f"/api/v1/workflows/{workflow_id}"))

    def run(self, workflow_id: int, input: str = "", *, idempotency_key: str | None = None) -> WorkflowRun:
        return WorkflowRun.from_dict(self._c.request(
            "POST", f"/api/v1/workflows/{workflow_id}/runs", json_body={"input": input},
            headers=_idem(idempotency_key)))

    def get_run(self, run_id: int) -> WorkflowRun:
        return WorkflowRun.from_dict(self._c.request("GET", f"/api/v1/workflow-runs/{run_id}"))

    def list_runs(self, *, workflow_id: int | None = None, trigger: str | None = None,
                   before_id: int | None = None, limit: int | None = None) -> list[WorkflowRun]:
        """One page of runs, newest first. ``trigger`` is ``manual``, ``schedule`` or ``goal``."""
        rows = self._c.request("GET", "/api/v1/workflow-runs", params={
            "workflow_id": workflow_id, "trigger": trigger, "before_id": before_id, "limit": limit})
        return [WorkflowRun.from_dict(r) for r in rows]

    def cancel_run(self, run_id: int) -> WorkflowRun:
        return WorkflowRun.from_dict(self._c.request("POST", f"/api/v1/workflow-runs/{run_id}/cancel"))

    def run_goal(self, goal: str, *, project_id: int | None = None, budget: dict[str, Any] | None = None,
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
        return WorkflowRun.from_dict(self._c.request("POST", "/api/v1/workflow-runs/goal", json_body=body,
                                                     headers=_idem(idempotency_key)))

    def wait_for_run(self, run_id: int, *, timeout: float = 900.0, poll_interval: float = 2.0) -> WorkflowRun:
        terminal = {"completed", "failed", "cancelled"}
        deadline = time.monotonic() + timeout
        while True:
            run = self.get_run(run_id)
            if run.status in terminal:
                return run
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Run {run_id} still {run.status} after {timeout}s")
            time.sleep(poll_interval)


class Goals(_Resource):
    def list(self, *, before_id: int | None = None, limit: int | None = None) -> list[Goal]:
        """One page, newest first; pass the last id as ``before_id`` for the next page."""
        rows = self._c.request("GET", "/api/v1/proactive/goals", params={"before_id": before_id, "limit": limit})
        return [Goal.from_dict(g) for g in rows]

    def get(self, goal_id: int) -> Goal:
        return Goal.from_dict(self._c.request("GET", f"/api/v1/proactive/goals/{goal_id}"))

    def create(self, title: str, *, description: str = "", run_prompt: str | None = None,
               importance: int = 3, deadline_at: str | None = None,
               interval_minutes: int | None = None,
               milestones: list[dict[str, Any]] | None = None) -> Goal:
        body = {"title": title, "description": description, "run_prompt": run_prompt,
                "importance": importance, "deadline_at": deadline_at, "interval_minutes": interval_minutes,
                "milestones": milestones}
        return Goal.from_dict(self._c.request(
            "POST", "/api/v1/proactive/goals", json_body={k: v for k, v in body.items() if v is not None}))

    def action(self, goal_id: int, action: str) -> Goal:
        """Lifecycle action: ``pause``, ``resume`` or ``cancel``."""
        return Goal.from_dict(self._c.request("POST", f"/api/v1/proactive/goals/{goal_id}/{action}"))


class Files(_Resource):
    def list(self, project_id: int, *, before_id: int | None = None, limit: int = 50) -> list[File]:
        rows = self._c.request("GET", f"/api/v1/projects/{project_id}/files",
                               params={"before_id": before_id, "limit": limit})
        return [File.from_dict(r) for r in rows]

    def upload(self, project_id: int, source: str | os.PathLike[str] | BinaryIO, *,
               filename: str | None = None, content_type: str = "application/octet-stream",
               idempotency_key: str | None = None) -> File:
        """Uploads a file. With an ``idempotency_key`` (16-64 chars of
        ``A-Za-z0-9_-``) a retried upload returns the original file instead
        of creating a duplicate."""
        if hasattr(source, "read"):
            handle, name, close = source, filename or "upload", False
        else:
            handle, name, close = open(source, "rb"), filename or os.path.basename(os.fspath(source)), True
        try:
            return File.from_dict(self._c.request(
                "POST", f"/api/v1/projects/{project_id}/files",
                files={"file": (name, handle, content_type)},
                headers={"Idempotency-Key": idempotency_key} if idempotency_key else None))
        finally:
            if close:
                handle.close()

    def get(self, file_id: int) -> File:
        return File.from_dict(self._c.request("GET", f"/api/v1/files/{file_id}"))

    def text(self, file_id: int) -> dict[str, Any]:
        return self._c.request("GET", f"/api/v1/files/{file_id}/text")

    def download(self, file_id: int) -> bytes:
        return self._c.request("GET", f"/api/v1/files/{file_id}/content", raw=True).content

    def delete(self, file_id: int) -> None:
        self._c.request("DELETE", f"/api/v1/files/{file_id}")


class Usage(_Resource):
    def summary(self) -> dict[str, Any]:
        return self._c.request("GET", "/api/v1/usage/summary")

    def quota(self) -> dict[str, Any]:
        return self._c.request("GET", "/api/v1/usage/quota")
