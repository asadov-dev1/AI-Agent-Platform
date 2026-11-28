"""Execution-event retention: compaction of superseded rows and archiving
(app/services/execution_event_retention.py), against real PostgreSQL.

What must hold: open executions are never touched; history, SSE replay /
reconnect and orchestration resume read archived events exactly as
before; batches are bounded, idempotent, safe to run twice at once,
roll back whole when interrupted, and never interfere with a concurrent
event writer.
"""
import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, text

import app.api.routes.realtime as realtime
import app.services.execution_event_retention as retention
from app.api.routes.realtime import stream_messages
from app.core.config import Settings, get_settings
from app.database.session import get_session_factory
from app.domain.conversations.models import Execution, ExecutionEvent, ExecutionEventArchive
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.workers import tasks as tasks_module
from tests.execution_fixtures import (
    append_event,
    create_conversation,
    create_pending_execution,
    create_user,
    finish_execution,
)

pytestmark = pytest.mark.asyncio


def _settings(**overrides) -> Settings:
    return get_settings().model_copy(update=overrides)


async def _age(session, execution_id: int, *, days: float) -> None:
    """Makes an execution look finished ``days`` ago (database clock)."""
    await session.execute(
        text("UPDATE executions SET completed_at = now() - make_interval(secs => :s) WHERE id = :id"),
        {"s": days * 86400, "id": execution_id},
    )
    await session.commit()


async def _finished(session, user, conv_id, *, days: float, deltas: int = 3, extra=()) -> int:
    execution_id = await create_pending_execution(session, user, conv_id)
    await append_event(session, execution_id, "execution_started")
    for i in range(deltas):
        await append_event(session, execution_id, "reply_delta", {"segment": "s1", "offset": i, "text": "x"})
    for event_type, payload in extra:
        await append_event(session, execution_id, event_type, payload)
    await append_event(session, execution_id, "message_update", {"status": "completed", "content": "done"})
    await finish_execution(session, execution_id)
    await _age(session, execution_id, days=days)
    return execution_id


async def _rows(session, model, execution_id: int) -> list[tuple]:
    result = await session.execute(
        select(model.event_id, model.sequence, model.event_type, model.created_at)
        .where(model.execution_id == execution_id)
        .order_by(model.sequence)
    )
    return [tuple(r) for r in result.all()]


async def _log(execution_id: int) -> list[tuple]:
    async with get_session_factory()() as session:
        events = await ExecutionEventRepository(session).get_all_events(execution_id)
        return [(e.event_id, e.sequence, e.event_type, e.created_at) for e in events]


async def _pass(**overrides):
    return await retention.run_retention_pass(get_session_factory(), _settings(**overrides))


async def _user_conv(session, name: str):
    user = await create_user(session, name)
    return user, await create_conversation(session, user)


# --------------------------------------------------------------------------
# Eligibility
# --------------------------------------------------------------------------


async def test_open_and_recent_executions_are_never_touched(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_open")
    pending = await create_pending_execution(s, user, conv)
    running = await create_pending_execution(s, user, conv)
    await append_event(s, running, "reply_delta", {"segment": "a", "offset": 0, "text": "hi"})
    # Open executions that are very old (e.g. awaiting recovery).
    await s.execute(
        text("UPDATE executions SET created_at = now() - interval '90 days' WHERE id IN (:a, :b)"),
        {"a": pending, "b": running},
    )
    await s.execute(text("UPDATE executions SET status = 'running' WHERE id = :b"), {"b": running})
    await s.commit()
    recent = await _finished(s, user, conv, days=0.5)  # inside the 24 h delta window
    before = {i: await _log(i) for i in (pending, running, recent)}

    report = await _pass()

    assert report.rows_archived == report.rows_compacted == 0
    for i in (pending, running, recent):
        assert await _log(i) == before[i]
    rows = (await s.execute(
        select(Execution.id, Execution.events_compacted_at, Execution.events_archived_at)
        .where(Execution.id.in_((pending, running, recent)))
    )).all()
    assert all(r.events_compacted_at is None and r.events_archived_at is None for r in rows)


async def test_compaction_deletes_only_superseded_deltas_and_is_idempotent(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_compact")
    old = await _finished(s, user, conv, days=2, deltas=4)
    before = await _log(old)

    report = await _pass()

    assert (report.executions_compacted, report.rows_compacted, report.rows_archived) == (1, 4, 0)
    after = await _log(old)
    assert after == [r for r in before if r[2] != "reply_delta"]
    assert [r[2] for r in after] == [
        "execution_queued", "agent_selected", "execution_started", "message_update", "execution_completed",
    ]
    # Still in the hot table, sequence numbers unchanged (gaps are fine
    # for every reader: they resume from "sequence > N").
    assert await _rows(s, ExecutionEventArchive, old) == []

    again = await _pass()
    assert (again.rows_compacted, again.executions_compacted, again.batches) == (0, 0, 0)
    assert await _log(old) == after


# --------------------------------------------------------------------------
# Archiving and archive retrieval
# --------------------------------------------------------------------------


async def test_archive_moves_whole_log_verbatim_and_reads_are_unchanged(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_archive")
    old = await _finished(s, user, conv, days=45, deltas=2, extra=[
        ("tool_started", {"tool_id": "calculator"}), ("tool_completed", {"tool_id": "calculator"}),
    ])
    keep = await _finished(s, user, conv, days=3, deltas=1)
    expected = [r for r in await _log(old) if r[2] != "reply_delta"]

    report = await _pass()

    assert report.executions_archived == 1 and report.rows_archived == len(expected)
    assert report.rows_compacted == 2 + 1  # old's deltas dropped at archive, keep's compacted
    assert await _rows(s, ExecutionEvent, old) == []
    assert await _rows(s, ExecutionEventArchive, old) == expected  # ids, seqs, timestamps kept
    assert await _log(old) == expected
    assert await _rows(s, ExecutionEventArchive, keep) == []

    async with get_session_factory()() as session:
        repo = ExecutionEventRepository(session)
        assert await repo.get_max_sequence(old) == expected[-1][1]
        assert await repo.count_events(old) == len(expected)
        page = await repo.list_owned_page(old, user.id, after_sequence=2, limit=2)
        assert [e.sequence for e in page] == [r[1] for r in expected if r[1] > 2][:2]
        assert await repo.list_owned_page(old, user.id + 999, after_sequence=0, limit=50) == []
        assert [e.event_type for e in await repo.get_events_by_type(old, "tool_started")] == ["tool_started"]
        third = expected[2]
        got = await repo.get_by_execution_and_sequence(old, third[1])
        assert (got.event_id, got.event_type) == (third[0], third[2])


async def test_history_api_serves_archived_events_and_keeps_the_ownership_boundary(
    independent_session_client,
):
    client = independent_session_client
    headers = {}
    for name in ("arch_alice", "arch_bob"):
        await client.post("/api/v1/auth/register", json={"username": name, "password": "hunter22222"})
        resp = await client.post("/api/v1/auth/login", json={"username": name, "password": "hunter22222"})
        headers[name] = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    async with get_session_factory()() as s:
        from app.repositories.user_repository import UserRepository

        alice = await UserRepository(s).get_by_username("arch_alice")
        conv = await create_conversation(s, alice)
        old = await _finished(s, alice, conv, days=40)

    url = f"/api/v1/executions/{old}/events"
    before = (await client.get(url, headers=headers["arch_alice"])).json()
    await _pass()
    after = (await client.get(url, headers=headers["arch_alice"])).json()

    assert after == [e for e in before if e["event_type"] != "reply_delta"]
    assert len(after) == 5
    paged = (await client.get(f"{url}?after_sequence={after[1]['sequence']}&limit=2", headers=headers["arch_alice"])).json()
    assert paged == after[2:4]
    assert (await client.get(url, headers=headers["arch_bob"])).status_code == 404
    assert (await client.get(f"/api/v1/executions/{old}", headers=headers["arch_alice"])).status_code == 200


async def test_sse_reconnect_replays_archived_executions(independent_session, monkeypatch):
    """A client returning with a cursor from before some executions ran
    gets them replayed from event 1, even after they were archived."""
    monkeypatch.setattr(realtime, "POLL_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(realtime, "MAX_STREAM_SECONDS", 0.2)
    s = independent_session
    user, conv = await _user_conv(s, "ret_sse")
    first = await _finished(s, user, conv, days=60)
    missed = await _finished(s, user, conv, days=50)
    await _pass()
    assert await _rows(s, ExecutionEvent, missed) == []

    request = AsyncMock()
    request.is_disconnected = AsyncMock(return_value=False)
    response = await stream_messages(conv, request, user, cursor=f"{first}:5")
    frames = []
    async with asyncio.timeout(10):
        async for frame in response.body_iterator:
            frames.append(frame)
            if frame["event"] == "stream_end":
                break
    replayed = [(f["event"]) for f in frames if "id" in f and f["event"] != "stream_ready"]
    # first: everything after sequence 5 (its deltas are gone, so seq 7, 8).
    # missed: all five retained events.
    assert replayed == [
        "message_update", "execution_completed",
        "execution_queued", "agent_selected", "execution_started", "message_update", "execution_completed",
    ]


async def test_orchestration_resume_still_finds_archived_contributions(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_contrib")
    old = await _finished(s, user, conv, days=40, extra=[
        ("execution_contribution", {"agent_id": "research_agent", "contribution": "facts"}),
    ])
    await _pass()
    assert await _rows(s, ExecutionEvent, old) == []
    async with get_session_factory()() as session:
        assert await tasks_module._persisted_contributions(session, old) == {"research_agent": "facts"}


async def test_late_append_to_an_archived_execution_continues_the_sequence(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_late")
    old = await _finished(s, user, conv, days=40)
    await _pass()
    last = (await _log(old))[-1][1]

    seq = await append_event(s, old, "execution_cancelled", {"cancelled_by": "user"})

    assert seq == last + 1
    log = await _log(old)
    assert [r[1] for r in log] == sorted({r[1] for r in log})  # no duplicate sequence
    assert log[-1][2] == "execution_cancelled"


async def test_deleting_the_conversation_removes_archived_events(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_cascade")
    old = await _finished(s, user, conv, days=40)
    await _pass()
    assert await _rows(s, ExecutionEventArchive, old)
    await s.execute(text("DELETE FROM conversations WHERE id = :c"), {"c": conv})
    await s.commit()
    assert await _rows(s, ExecutionEventArchive, old) == []


# --------------------------------------------------------------------------
# Batching, duplicate runs, interruption, concurrent writes
# --------------------------------------------------------------------------


async def test_batches_are_bounded_and_later_passes_resume(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_batch")
    ids = [await _finished(s, user, conv, days=40, deltas=1) for _ in range(5)]

    one = await _pass(execution_event_retention_batch_size=2, execution_event_retention_max_batches=1)
    assert (one.batches, one.executions_archived, one.archive_backlog) == (1, 2, 3)
    # Oldest first: completed_at ties broken by id.
    archived = set((await s.execute(
        select(Execution.id).where(Execution.events_archived_at.is_not(None))
    )).scalars())
    assert archived == set(ids[:2])

    rest = await _pass(execution_event_retention_batch_size=2, execution_event_retention_max_batches=10)
    assert rest.executions_archived == 3 and rest.archive_backlog == 0 and rest.compaction_backlog == 0
    for i in ids:
        assert await _rows(s, ExecutionEvent, i) == []
        assert len(await _rows(s, ExecutionEventArchive, i)) == 5


async def test_concurrent_passes_take_disjoint_batches(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_dupe")
    ids = [await _finished(s, user, conv, days=40, deltas=2) for _ in range(12)]
    expected = {i: [r for r in await _log(i) if r[2] != "reply_delta"] for i in ids}

    reports = await asyncio.gather(*(
        _pass(execution_event_retention_batch_size=3) for _ in range(4)
    ))

    assert sum(r.executions_archived for r in reports) == 12
    assert sum(r.rows_archived for r in reports) == 12 * 5
    assert all(r.failures == 0 for r in reports)
    for i in ids:
        assert await _log(i) == expected[i]
    total = await s.scalar(select(func.count()).select_from(ExecutionEventArchive))
    assert total == 12 * 5


async def test_an_interrupted_batch_rolls_back_whole_and_the_next_pass_completes(
    independent_session, monkeypatch
):
    s = independent_session
    user, conv = await _user_conv(s, "ret_crash")
    old = await _finished(s, user, conv, days=40)
    before = await _log(old)

    real_update = retention.update

    def crash(*a, **k):  # fails AFTER the delete+insert ran in the batch
        raise RuntimeError("worker killed mid-batch")

    monkeypatch.setattr(retention, "update", crash)
    report = await _pass()
    assert report.failures == 1 and report.executions_archived == 0
    assert await _log(old) == before  # nothing moved, nothing dropped
    assert await _rows(s, ExecutionEventArchive, old) == []

    monkeypatch.setattr(retention, "update", real_update)
    report = await _pass()
    assert report.failures == 0 and report.executions_archived == 1
    assert await _log(old) == [r for r in before if r[2] != "reply_delta"]


async def test_a_concurrent_writer_is_skipped_not_blocked_and_its_event_survives(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_write")
    busy = await _finished(s, user, conv, days=40)
    idle = await _finished(s, user, conv, days=40)

    async with get_session_factory()() as writer:
        # A writer holds the execution's append lock with an uncommitted event.
        seq = await ExecutionEventRepository(writer).append(busy, "execution_cancelled", {"execution_id": busy})
        async with asyncio.timeout(10):  # must not wait for the writer
            report = await _pass()
        assert report.executions_archived == 1
        await writer.commit()

    assert await _rows(s, ExecutionEvent, idle) == []
    assert (await _rows(s, ExecutionEventArchive, busy)) == []
    assert (await _log(busy))[-1][1:3] == (seq, "execution_cancelled")

    report = await _pass()
    assert report.executions_archived == 1
    log = await _log(busy)
    assert log[-1][1:3] == (seq, "execution_cancelled")
    assert await _rows(s, ExecutionEvent, busy) == []


async def test_disabled_retention_is_a_no_op(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_off")
    old = await _finished(s, user, conv, days=40)
    before = await _log(old)
    report = await _pass(execution_event_retention_enabled=False)
    assert report.batches == 0 and await _log(old) == before


async def test_celery_task_runs_a_pass(independent_session):
    s = independent_session
    user, conv = await _user_conv(s, "ret_task")
    old = await _finished(s, user, conv, days=40)
    result = await asyncio.to_thread(tasks_module.retain_execution_events.run)
    assert result["executions_archived"] == 1 and result["failures"] == 0
    assert await _rows(s, ExecutionEvent, old) == []


async def test_archive_window_cannot_be_shorter_than_the_delta_window():
    with pytest.raises(ValueError):
        _settings_validated(execution_event_delta_retention_hours=72, execution_event_archive_after_days=2)


def _settings_validated(**kw):
    return Settings(**{**get_settings().model_dump(), **kw})
