#!/usr/bin/env python3
"""Deterministic, loopback-only stand-in for the LLM provider (E2E only).

The isolated E2E stack (scripts/e2e_stack.sh) points OPENROUTER_BASE_URL and
EMBEDDING_BASE_URL here, so browser, extension and SDK end-to-end runs never
send prompts or the real API key to an external provider, cost nothing, and
work on hosted CI runners without secrets.

It speaks the subset of the OpenAI-compatible API the platform uses
(app/clients/llm/openrouter_client.py, app/clients/embedding_client.py):

* POST .../chat/completions, non-streaming, or streaming when the body
  says ``"stream": true`` (OpenAI-compatible SSE: one chunk per word,
  E2E_LLM_STUB_TOKEN_DELAY seconds apart (default 0; a non-streaming
  reply waits the same total before it is sent), tool calls in two
  argument fragments, then a usage chunk and ``data: [DONE]``)
  - task-analyzer prompt  -> a valid TaskAnalysisResult JSON object
  - tools offered, the latest user turn mentions "calculator" and no tool
    result yet            -> one `calculator` tool call with the expression
  - a tool result present -> "The result is <tool output>.", after
                             E2E_LLM_STUB_TOOL_DELAY seconds (default 0), so
                             a browser test can drop the connection while an
                             execution is genuinely still running
  - anything else         -> a short fixed confirmation, repeated
                             E2E_LLM_STUB_REPLY_REPEAT times (default 1)
* POST .../embeddings     -> a deterministic unit vector (EMBEDDING_DIMENSIONS)

Standard library only. Binds 127.0.0.1; refuses any other host.

    python3 scripts/e2e_llm_stub.py --port 8119
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_EXPR = re.compile(r"[0-9][0-9\s+\-*/%().]*[0-9)]")
_MAX_BODY = 2 * 1024 * 1024
REPLY = "E2E stub reply: confirmed."


def _usage() -> dict:
    return {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def _text(messages: list) -> str:
    return "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))


def chat_reply(body: dict) -> dict:
    messages = body.get("messages") or []
    repeat = max(1, int(os.environ.get("E2E_LLM_STUB_REPLY_REPEAT", "1")))
    message: dict = {"role": "assistant", "content": " ".join([REPLY] * repeat)}
    if "task analysis engine" in _text(messages):
        message["content"] = json.dumps({
            "task_category": "general", "complexity": "low",
            "required_agents": ["general"], "required_tools": [],
            "estimated_risk_level": "low", "suggested_execution_steps": ["Answer the request"],
        })
    else:
        tool_results = [m for m in messages if isinstance(m, dict) and m.get("role") == "tool"]
        users = [m for m in messages if isinstance(m, dict) and m.get("role") == "user"]
        last_user = str(users[-1].get("content") or "") if users else ""
        tool_names = {
            (t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)
        }
        if tool_results:
            time.sleep(float(os.environ.get("E2E_LLM_STUB_TOOL_DELAY", "0")))
            message["content"] = f"The result is {tool_results[-1].get('content')}."
        elif "calculator" in tool_names and "calculator" in last_user.lower():
            match = _EXPR.search(last_user)
            message = {
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": "call_e2e_1", "type": "function",
                    "function": {"name": "calculator",
                                 "arguments": json.dumps({"expression": match.group(0).strip() if match else "1+1"})},
                }],
            }
    return {
        "id": "chatcmpl-e2e", "object": "chat.completion", "model": body.get("model") or "stub",
        "choices": [{"index": 0, "message": message,
                     "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
        "usage": _usage(),
    }


def stream_chunks(response: dict) -> list[dict]:
    """The streaming form of a chat_reply() response: what the platform's
    streaming client (OpenRouterClient._stream) parses."""
    message = response["choices"][0]["message"]
    base = {"id": response["id"], "object": "chat.completion.chunk", "model": response["model"]}

    def chunk(delta: dict, finish: str | None = None) -> dict:
        return {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    chunks = [chunk({"role": "assistant", "content": ""})]
    for index, call in enumerate(message.get("tool_calls") or []):
        arguments = call["function"]["arguments"]
        half = len(arguments) // 2
        chunks.append(chunk({"tool_calls": [{"index": index, "id": call["id"], "type": "function",
                                             "function": {"name": call["function"]["name"],
                                                          "arguments": arguments[:half]}}]}))
        chunks.append(chunk({"tool_calls": [{"index": index, "function": {"arguments": arguments[half:]}}]}))
    for word in re.findall(r"\S+\s*", message.get("content") or ""):
        chunks.append(chunk({"content": word}))
    chunks.append(chunk({}, response["choices"][0]["finish_reason"]))
    chunks.append({**base, "choices": [], "usage": response["usage"]})
    return chunks


def embedding(text: str, dims: int) -> list[float]:
    seed = hashlib.sha256(text.encode()).digest()
    raw = [((seed[i % len(seed)] + i) % 251) / 251.0 + 0.01 for i in range(dims)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class Handler(BaseHTTPRequestHandler):
    dims = 1536

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, response: dict) -> None:
        delay = float(os.environ.get("E2E_LLM_STUB_TOKEN_DELAY", "0"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(b": stub processing\n\n")
        for item in stream_chunks(response):
            if delay and item["choices"] and item["choices"][0]["delta"].get("content"):
                time.sleep(delay)
            self.wfile.write(f"data: {json.dumps(item)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_GET(self) -> None:  # noqa: N802
        self._send(200 if self.path == "/health" else 404, {"ok": self.path == "/health"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > _MAX_BODY:
            self._send(400, {"error": "bad length"})
            return
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            self._send(400, {"error": "bad json"})
            return
        if self.path.endswith("/chat/completions") and body.get("stream"):
            self._stream(chat_reply(body))
        elif self.path.endswith("/chat/completions"):
            reply = chat_reply(body)
            # Same generation time as the streamed form, delivered at once.
            words = len(re.findall(r"\S+\s*", reply["choices"][0]["message"].get("content") or ""))
            time.sleep(float(os.environ.get("E2E_LLM_STUB_TOKEN_DELAY", "0")) * words)
            self._send(200, reply)
        elif self.path.endswith("/embeddings"):
            text = body.get("input") if isinstance(body.get("input"), str) else json.dumps(body.get("input"))
            self._send(200, {"object": "list", "data": [{"index": 0, "embedding": embedding(text, self.dims)}],
                             "usage": {"prompt_tokens": 1, "total_tokens": 1}})
        else:
            self._send(404, {"error": "unknown path"})

    def log_message(self, fmt: str, *args) -> None:  # path + status only, never bodies
        sys.stderr.write("stub %s\n" % (fmt % args))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8119)
    args = parser.parse_args()
    # Inside the disposable image stack (scripts/e2e_image_stack.sh) the stub
    # runs in its own container on an internal-only network with no published
    # port; only there may it bind all interfaces of that container.
    in_container = os.environ.get("E2E_LLM_STUB_IN_CONTAINER") == "1" and args.host == "0.0.0.0"
    if args.host not in ("127.0.0.1", "localhost", "::1") and not in_container:
        print("refusing: the stub binds loopback only", file=sys.stderr)
        return 2
    Handler.dims = int(os.environ.get("EMBEDDING_DIMENSIONS", "1536"))
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
