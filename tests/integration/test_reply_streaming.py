"""Token streaming through the real chat worker and real PostgreSQL.

The provider's streaming HTTP exit point (OpenRouterClient._stream) is
scripted: each fake call reports text through the worker's real
TextStream (ReplyStreamRecorder) exactly as the real client does --
begin(), delta() per fragment, end() on success -- and returns the
assembled response. Everything downstream is real: FallbackLLMClient,
BaseAgent's tool loop, the recorder's ownership check and coalescing,
ExecutionEventRepository, the message/execution state machine.
"""
import json
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.clients.llm.exceptions import ProviderError
from app.core.config import get_settings
from app.domain.conversations.models import ExecutionEvent, Message
from app.domain.usages.models import UsageRecord
from app.workers import tasks as tasks_module
from app.workers.execution_recovery import ExecutionLeaseLost
from tests.platform_helpers import fake_analyzer, register_and_login

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("approving_reviewer")]


def _usage(prompt=10, completion=5):
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def _text_response(text, usage=None):
    return {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": usage or _usage()}


def _tool_response(expression):
    return {
        "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "calculator", "arguments": json.dumps({"expression": expression})},
        }]}}],
        "usage": _usage(),
    }


async def _setup(client, monkeypatch, name):
    headers = await register_and_login(client, name)
    fake_analyzer(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "enable_self_review", False)
    monkeypatch.setattr(settings, "llm_streaming_enabled", True)
    # Every fragment is its own event: deterministic event counts.
    monkeypatch.setattr(settings, "llm_stream_flush_interval_ms", 0)
    conversation = await client.post("/api/v1/conversations", json={}, headers=headers)
    conversation_id = conversation.json()["id"]
    sent = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "what is 6*7?"}, headers=headers,
    )
    assert sent.status_code == 202, sent.text
    return headers, sent.json()["id"]


async def _events(session, execution_id):
    session.expire_all()
    rows = await session.execute(
        select(ExecutionEvent)
        .where(ExecutionEvent.execution_id == execution_id)
        .order_by(ExecutionEvent.sequence)
    )
    return list(rows.scalars().all())


def _segments(events):
    """{segment: assembled text}, in first-seen order, checking offsets."""
    texts: dict[str, str] = {}
    for event in events:
        if event.event_type != "reply_delta":
            continue
        payload = event.payload
        current = texts.setdefault(payload["segment"], "")
        assert payload["offset"] == len(current), "fragments must be contiguous"
        texts[payload["segment"]] = current + payload["text"]
    return texts


async def test_reply_streams_as_durable_deltas_before_the_final_message(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    _headers, execution_id = await _setup(client, monkeypatch, "stream_plain")
    fragments = ["The ", "answer ", "is ", "42."]
    seen_mid_stream = []

    async def fake_stream(self, payload, on_text):
        assert payload["model"]
        await on_text.begin()
        for index, fragment in enumerate(fragments):
            await on_text.delta(fragment)
            if index == 1:
                # Mid-generation the already streamed text is committed
                # and readable from another session: genuinely incremental.
                seen_mid_stream.extend(
                    e.payload["text"] for e in await _events(session, execution_id)
                    if e.event_type == "reply_delta"
                )
        await on_text.end()
        return _text_response("".join(fragments), _usage(12, 4))

    with patch.object(tasks_module.OpenRouterClient, "_stream", new=fake_stream):
        await tasks_module._process_chat_message_async(execution_id)

    assert seen_mid_stream == ["The ", "answer "]
    events = await _events(session, execution_id)
    types = [e.event_type for e in events]
    assert types.count("reply_delta") == 4
    # Deltas precede the authoritative final message and completion.
    assert types.index("message_update") > max(i for i, t in enumerate(types) if t == "reply_delta")
    assert types[-1] == "execution_completed"
    assert list(_segments(events).values()) == ["The answer is 42."]

    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.status == "completed" and message.content == "The answer is 42."
    usage = (await session.execute(select(UsageRecord))).scalar_one()
    assert (usage.input_tokens, usage.output_tokens) == (12, 4)


async def test_tool_round_starts_a_new_segment(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    _headers, execution_id = await _setup(client, monkeypatch, "stream_tools")
    calls = []

    async def fake_stream(self, payload, on_text):
        calls.append(payload)
        await on_text.begin()
        if len(calls) == 1:
            await on_text.delta("Let me calculate. ")
            await on_text.end()
            return _tool_response("6*7")
        assert payload["messages"][-1]["role"] == "tool"
        for fragment in ["Six times seven ", "is 42."]:
            await on_text.delta(fragment)
        await on_text.end()
        return _text_response("Six times seven is 42.")

    with patch.object(tasks_module.OpenRouterClient, "_stream", new=fake_stream):
        await tasks_module._process_chat_message_async(execution_id)

    events = await _events(session, execution_id)
    types = [e.event_type for e in events]
    segments = list(_segments(events).values())
    assert segments == ["Let me calculate. ", "Six times seven is 42."]
    # The tool ran between the two segments.
    first_tool = types.index("tool_started")
    reply_positions = [i for i, t in enumerate(types) if t == "reply_delta"]
    assert reply_positions[0] < first_tool < reply_positions[1]
    assert "tool_completed" in types
    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.content == "Six times seven is 42."


async def test_fallback_model_supersedes_a_partially_streamed_segment(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    settings = get_settings()
    primary = settings.model_for_low_complexity
    monkeypatch.setattr(settings, "model_fallbacks", json.dumps({primary: ["backup/model"]}))
    _headers, execution_id = await _setup(client, monkeypatch, "stream_fallback")

    async def fake_stream(self, payload, on_text):
        await on_text.begin()
        if payload["model"] == primary:
            await on_text.delta("Partial from prim")
            raise ProviderError("LLM provider reported an error during streaming")
        await on_text.delta("Served by backup.")
        await on_text.end()
        return _text_response("Served by backup.")

    with patch.object(tasks_module.OpenRouterClient, "_stream", new=fake_stream):
        await tasks_module._process_chat_message_async(execution_id)

    events = await _events(session, execution_id)
    segments = _segments(events)
    assert list(segments.values()) == ["Partial from prim", "Served by backup."]
    types = [e.event_type for e in events]
    assert types.index("model_fallback") < [i for i, t in enumerate(types) if t == "reply_delta"][1]
    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.status == "completed" and message.content == "Served by backup."


async def test_provider_failure_mid_stream_fails_the_execution_cleanly(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    _headers, execution_id = await _setup(client, monkeypatch, "stream_failure")
    monkeypatch.setattr(get_settings(), "model_fallbacks", "{}")

    async def fake_stream(self, payload, on_text):
        await on_text.begin()
        await on_text.delta("Half an ans")
        raise ProviderError("LLM provider stream ended before completion")

    with patch.object(tasks_module.OpenRouterClient, "_stream", new=fake_stream):
        await tasks_module._process_chat_message_async(execution_id)

    types = [e.event_type for e in await _events(session, execution_id)]
    assert "reply_delta" in types and types[-1] == "execution_failed"
    assert "message_update" not in types
    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.status == "failed"
    # No usage is recorded for a failed reply.
    assert (await session.execute(select(UsageRecord))).first() is None


async def test_cancel_during_streaming_stops_the_attempt_at_the_next_flush(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    headers, execution_id = await _setup(client, monkeypatch, "stream_cancel")
    delivered_after_cancel = []

    async def fake_stream(self, payload, on_text):
        await on_text.begin()
        await on_text.delta("Before cancel. ")
        response = await client.post(f"/api/v1/executions/{execution_id}/cancel", headers=headers)
        assert response.status_code == 200, response.text
        await on_text.delta("After cancel.")  # must not be persisted
        delivered_after_cancel.append(True)  # unreachable: the flush stops the attempt
        await on_text.end()
        return _text_response("Before cancel. After cancel.")

    with patch.object(tasks_module.OpenRouterClient, "_stream", new=fake_stream):
        with pytest.raises(ExecutionLeaseLost):
            await tasks_module._process_chat_message_async(execution_id)

    assert delivered_after_cancel == []
    events = await _events(session, execution_id)
    types = [e.event_type for e in events]
    assert types[-1] == "execution_cancelled"
    assert list(_segments(events).values()) == ["Before cancel. "]
    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.status == "failed" and message.error == "Cancelled by user"


async def test_streaming_disabled_uses_the_single_request_fallback(
    independent_session_client, independent_session, monkeypatch
):
    client, session = independent_session_client, independent_session
    _headers, execution_id = await _setup(client, monkeypatch, "stream_disabled")
    monkeypatch.setattr(get_settings(), "llm_streaming_enabled", False)

    async def fake_post(self, payload):
        assert "stream" not in payload
        return _text_response("whole reply")

    async def no_stream(self, payload, on_text):  # pragma: no cover - must not run
        raise AssertionError("streaming request made while streaming is disabled")

    with patch.object(tasks_module.OpenRouterClient, "_post", new=fake_post), patch.object(
        tasks_module.OpenRouterClient, "_stream", new=no_stream
    ):
        await tasks_module._process_chat_message_async(execution_id)

    types = [e.event_type for e in await _events(session, execution_id)]
    assert "reply_delta" not in types and "message_update" in types
    message = (await session.execute(select(Message).where(Message.id == execution_id))).scalar_one()
    assert message.content == "whole reply"
