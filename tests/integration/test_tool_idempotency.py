"""Durable tool-level idempotency (app/tools/idempotency.py) against real
PostgreSQL: recovery replays, a worker crash at every persistence boundary,
concurrent duplicate dispatch, a lost result write, provider-native keys,
uncertain-outcome reconciliation (by the tool and by the owner), failed-call
retry, approval and cancellation interactions, cross-user isolation, and
read-only tools staying out of the ledger.

A worker crash is simulated by ``WorkerKilled`` (a BaseException, so no
``except Exception`` handles it), raised at the boundary under test; the
next dispatch is a new ``OperationLedger`` under the next fencing attempt,
exactly as a recovered run builds one.
"""
import asyncio
from typing import Any

import pytest
from sqlalchemy import select, text

from app.domain.tool_operations.models import ToolOperation
from app.domain.workflows.models import WorkflowRun
from app.repositories.tool_operation_repository import ToolOperationRepository
from app.tools import idempotency
from app.tools.base import SideEffect, Tool, ToolContext, ToolExecutionError, ToolOutcomeUncertain, ToolRiskLevel
from app.tools.calculator_tool import CalculatorTool
from app.tools.executor import ToolExecutor
from app.tools.idempotency import OperationLedger, OperationScope, record_operation_reference
from tests.platform_helpers import register_and_login, user_id_of


class WorkerKilled(BaseException):
    """Stands in for SIGKILL."""


class ExternalSystem:
    """The outside world: counts effects; optionally dedups by key."""

    def __init__(self) -> None:
        self.effects: list[dict] = []
        self.by_key: dict[str, str] = {}
        self.keys_seen: list[str | None] = []


class FakeTool(Tool):
    risk_level = ToolRiskLevel.medium
    needs_context = True
    execution_timeout = 0.5
    input_schema = {"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"],
                    "additionalProperties": False}

    def __init__(self, world: ExternalSystem, *, tool_id="fake_post", effect=SideEffect.external,
                 provider=False, requires_approval=False, reconcilable=False):
        self.id = tool_id
        self.description = "test tool"
        self.side_effect = effect
        self.requires_approval = requires_approval
        self._provider = provider
        self._reconcilable = reconcilable
        self.world = world
        self.calls = 0
        self.fail_next: list[BaseException] = []  # raised BEFORE the effect
        self.die_after_effect = False
        self.block: asyncio.Event | None = None
        self.started = asyncio.Event()

    async def provider_idempotency(self, arguments, context) -> bool:
        return self._provider

    async def reconcile(self, arguments, context, reference):
        if not self._reconcilable or not reference:
            return None
        found = [e for e in self.world.effects if e["ref"] == reference.get("ref")]
        if not found:
            raise ToolExecutionError("not executed")
        return f"done {found[0]['item']} (reconciled)"

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        self.calls += 1
        self.started.set()
        if self.fail_next:
            raise self.fail_next.pop(0)
        key = arguments.get("_idempotency_key")
        self.world.keys_seen.append(key)
        if key is not None and key in self.world.by_key:
            return self.world.by_key[key]  # the provider deduplicated it
        if self.block is not None:
            await self.block.wait()
        ref = f"r{len(self.world.effects) + 1}"
        await record_operation_reference({"ref": ref})
        self.world.effects.append({"item": arguments["item"], "ref": ref})
        result = f"done {arguments['item']} #{len(self.world.effects)}"
        if key is not None:
            self.world.by_key[key] = result
        if self.die_after_effect:
            self.die_after_effect = False
            raise WorkerKilled()
        return result


class Registry:
    def __init__(self, *tools: Tool):
        self._tools = {t.id: t for t in tools}

    def get(self, tool_id):
        return self._tools.get(tool_id)


@pytest.fixture(autouse=True)
def _fast_takeover(monkeypatch):
    monkeypatch.setattr(idempotency, "TAKEOVER_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(idempotency, "_POLL_SECONDS", 0.05)


async def _user(session, name: str) -> int:
    uid = (await session.execute(
        text("INSERT INTO users (username, password_hash, is_active) VALUES (:n, 'x', true) RETURNING id"),
        {"n": name},
    )).scalar_one()
    await session.commit()
    return uid


async def _run(session, user_id: int) -> int:
    run = WorkflowRun(user_id=user_id, trigger="goal", definition={}, status="running", input="")
    session.add(run)
    await session.commit()
    return run.id


def _executor(tool: Tool, user_id: int, run_id: int, attempt: int = 0, *, step="s1", gate=None) -> ToolExecutor:
    ledger = OperationLedger(OperationScope(user_id=user_id, attempt=attempt, workflow_run_id=run_id), step)
    context = ToolContext(user_id=user_id, operations=ledger)
    return ToolExecutor(Registry(tool), context=context, approval_gate=gate)


async def _rows(session) -> list[ToolOperation]:
    rows = list((await session.execute(
        select(ToolOperation).order_by(ToolOperation.id).execution_options(populate_existing=True)
    )).scalars())
    session.expunge_all()  # plain snapshots: a rollback must not expire them
    await session.rollback()
    return rows


@pytest.fixture
async def owner(independent_session):
    uid = await _user(independent_session, "idem_owner")
    return uid, await _run(independent_session, uid)


# --- success and recovery ----------------------------------------------------


async def test_completed_operation_is_replayed_on_recovery_without_executing_again(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    first = await _executor(tool, uid, run_id, attempt=0).execute("fake_post", {"item": "a"})
    assert first.success and first.output == "done a #1" and first.operation_status == "completed"

    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert again.success and again.replayed and again.output == "done a #1"
    assert tool.calls == 1 and len(world.effects) == 1
    (row,) = await _rows(independent_session)
    assert row.status == "completed" and row.tries == 1 and row.result_sealed and "done a" not in row.result_sealed
    assert row.summary == {"item": "a"}


async def test_identical_calls_in_one_pass_are_distinct_operations(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    executor = _executor(tool, uid, run_id)
    await executor.execute("fake_post", {"item": "a"})
    await executor.execute("fake_post", {"item": "a"})
    assert len(world.effects) == 2  # a deliberate second call is a second operation

    replay = _executor(tool, uid, run_id, attempt=1)
    outs = [(await replay.execute("fake_post", {"item": "a"})).output for _ in range(2)]
    assert outs == ["done a #1", "done a #2"] and len(world.effects) == 2


# --- a crash at every persistence boundary -----------------------------------


@pytest.mark.parametrize("boundary", ["before_intent", "after_intent", "before_effect", "after_effect",
                                      "before_result_write", "after_result_write"])
async def test_worker_crash_at_each_persistence_boundary(independent_session, owner, monkeypatch, boundary):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    repo = ToolOperationRepository
    originals = {"insert_pending": repo.insert_pending, "start": repo.start, "finish": repo.finish}

    def kill(name):
        async def boom(self, *a, **kw):
            raise WorkerKilled()
        monkeypatch.setattr(repo, name, boom)

    if boundary == "before_intent":
        kill("insert_pending")
    elif boundary == "after_intent":
        kill("start")  # intent is committed; 'executing' never is
    elif boundary == "before_effect":
        tool.fail_next = [WorkerKilled()]
    elif boundary == "after_effect":
        tool.die_after_effect = True
    elif boundary == "before_result_write":
        kill("finish")

    if boundary == "after_result_write":
        await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    else:
        with pytest.raises(WorkerKilled):
            await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    for name, fn in originals.items():
        monkeypatch.setattr(repo, name, fn)
    effects_before = len(world.effects)

    recovered = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    rows = await _rows(independent_session)
    if boundary in ("before_intent", "after_intent"):
        # Nothing had started: the recovered attempt performs it, once.
        assert recovered.success and len(world.effects) == 1
        assert [r.status for r in rows] == ["completed"]
    elif boundary == "after_result_write":
        assert recovered.success and recovered.replayed and len(world.effects) == 1
    else:
        # The call had started; whether it took effect is unknowable here
        # (before_effect: it did not; after_effect / before_result_write: it
        # did). Never repeated blindly: held as uncertain.
        assert not recovered.success and recovered.operation_status == "uncertain"
        assert "UNCERTAIN" in recovered.output
        assert len(world.effects) == effects_before
        assert [r.status for r in rows] == ["uncertain"]


async def test_repeatable_tool_interrupted_mid_call_runs_again(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world, tool_id="fake_write", effect=SideEffect.repeatable)
    tool.die_after_effect = True
    with pytest.raises(WorkerKilled):
        await _executor(tool, uid, run_id).execute("fake_write", {"item": "a"})
    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_write", {"item": "a"})
    assert again.success and not again.replayed and tool.calls == 2
    (row,) = await _rows(independent_session)
    assert row.status == "completed" and row.tries == 2 and row.attempt == 1


async def test_predecessor_still_in_flight_is_awaited_not_duplicated(independent_session, owner):
    """A 'dead' predecessor that is merely slow finishes and records the
    truth; the successor waits for it instead of re-running the call."""
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    tool.execution_timeout = 3.0
    tool.block = asyncio.Event()
    zombie = asyncio.create_task(_executor(tool, uid, run_id, attempt=0).execute("fake_post", {"item": "a"}))
    await tool.started.wait()
    successor = asyncio.create_task(_executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"}))
    await asyncio.sleep(0.3)
    tool.block.set()
    first, second = await zombie, await successor
    assert first.output == second.output == "done a #1" and second.replayed
    assert len(world.effects) == 1


# --- concurrency ---------------------------------------------------------------


async def test_concurrent_duplicate_dispatch_executes_once(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    tool.execution_timeout = 3.0
    tool.block = asyncio.Event()
    tasks = [asyncio.create_task(_executor(tool, uid, run_id).execute("fake_post", {"item": "a"})) for _ in range(4)]
    await tool.started.wait()
    await asyncio.sleep(0.2)
    tool.block.set()
    results = await asyncio.gather(*tasks)
    assert tool.calls == 1 and len(world.effects) == 1
    assert all(r.success and r.output == "done a #1" for r in results)
    assert sum(r.replayed for r in results) == 3
    assert len(await _rows(independent_session)) == 1


# --- lost result write -----------------------------------------------------------


async def test_effect_succeeds_but_result_write_fails(independent_session, owner, monkeypatch):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)

    async def db_down(self, *a, **kw):
        raise ConnectionError("database unavailable")

    original = ToolOperationRepository.finish
    monkeypatch.setattr(ToolOperationRepository, "finish", db_down)
    result = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    # The effect happened: the agent gets its real result, not a failure.
    assert result.success and result.output == "done a #1"
    (row,) = await _rows(independent_session)
    assert row.status == "executing"  # never assumed failed
    monkeypatch.setattr(ToolOperationRepository, "finish", original)

    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert again.operation_status == "uncertain" and len(world.effects) == 1


async def test_lost_result_is_reconciled_from_the_recorded_reference(independent_session, owner, monkeypatch):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world, reconcilable=True)

    async def db_down(self, *a, **kw):
        raise ConnectionError("database unavailable")

    original = ToolOperationRepository.finish
    monkeypatch.setattr(ToolOperationRepository, "finish", db_down)
    await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    monkeypatch.setattr(ToolOperationRepository, "finish", original)
    (row,) = await _rows(independent_session)
    assert row.reference == {"ref": "r1"}

    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert again.success and again.replayed and again.output == "done a (reconciled)"
    (row,) = await _rows(independent_session)
    assert row.status == "completed" and row.resolution == "reconciled" and len(world.effects) == 1


async def test_reconciliation_proving_no_effect_lets_the_call_run(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world, reconcilable=True)
    tool.die_after_effect = True
    with pytest.raises(WorkerKilled):
        await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    world.effects.clear()  # the external system rolled the effect back
    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert again.success and not again.replayed and len(world.effects) == 1
    (row,) = await _rows(independent_session)
    assert row.status == "completed" and row.tries == 2


# --- provider-native idempotency ---------------------------------------------------


async def test_provider_idempotency_key_is_stable_and_interrupted_call_is_resent(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world, provider=True)
    tool.die_after_effect = True
    with pytest.raises(WorkerKilled):
        await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    # Re-sent with the SAME key; the provider deduplicated it.
    assert again.success and again.output == "done a #1"
    assert len(world.keys_seen) == 2 and world.keys_seen[0] == world.keys_seen[1] is not None
    assert len(world.effects) == 1
    (row,) = await _rows(independent_session)
    assert row.provider_idempotent and row.status == "completed" and row.operation_key == world.keys_seen[0]


async def test_model_cannot_supply_the_idempotency_key(independent_session, owner):
    uid, run_id = owner
    tool = FakeTool(ExternalSystem(), provider=True)
    result = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a", "_idempotency_key": "x"})
    assert not result.success and "Invalid arguments" in result.output


# --- failed operations ---------------------------------------------------------------


async def test_failed_operation_is_retried(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world)
    tool.fail_next = [ToolExecutionError("service said 400")]
    first = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    assert not first.success and first.operation_status == "failed"
    second = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    assert second.success and len(world.effects) == 1
    (row,) = await _rows(independent_session)
    assert row.status == "completed" and row.tries == 2 and row.error is None


async def test_tool_reported_uncertain_outcome_is_not_retried(independent_session, owner):
    uid, run_id = owner
    tool = FakeTool(ExternalSystem())
    tool.fail_next = [ToolOutcomeUncertain("sent, no answer")]
    first = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    assert first.operation_status == "uncertain"
    second = await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    assert second.operation_status == "uncertain" and tool.calls == 1


async def test_timeout_of_external_call_is_uncertain_but_repeatable_is_retryable(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    external = FakeTool(world)
    external.block = asyncio.Event()  # never released: times out
    out = await _executor(external, uid, run_id).execute("fake_post", {"item": "a"})
    assert out.operation_status == "uncertain"
    repeatable = FakeTool(world, tool_id="fake_write", effect=SideEffect.repeatable)
    repeatable.block = asyncio.Event()
    out = await _executor(repeatable, uid, run_id).execute("fake_write", {"item": "b"})
    assert out.operation_status == "failed"


# --- owner reconciliation through the API, isolation ------------------------------------


async def test_owner_resolves_uncertain_operations_and_other_users_cannot(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "idem_api_owner")
    other = await register_and_login(client, "idem_api_other")
    uid = await user_id_of(client, headers)
    run_id = await _run(session, uid)
    world = ExternalSystem()
    tool = FakeTool(world)
    for item in ("a", "b"):
        tool.fail_next = [ToolOutcomeUncertain("sent, no answer")]
        await _executor(tool, uid, run_id).execute("fake_post", {"item": item})

    listed = (await client.get("/api/v1/tool-operations?status=uncertain", headers=headers)).json()
    assert [o["status"] for o in listed] == ["uncertain", "uncertain"]
    assert listed[0]["workflow_run_id"] == run_id and "result" not in listed[0] and listed[0]["has_result"] is False
    op_b, op_a = listed[0]["id"], listed[1]["id"]

    # Another user sees nothing and cannot resolve.
    assert (await client.get("/api/v1/tool-operations", headers=other)).json() == []
    r = await client.post(f"/api/v1/tool-operations/{op_a}/resolve", json={"outcome": "completed"}, headers=other)
    assert r.status_code == 404

    r = await client.post(f"/api/v1/tool-operations/{op_a}/resolve", json={"outcome": "completed"}, headers=headers)
    assert r.status_code == 200 and r.json()["resolution"] == "user_confirmed_completed"
    r = await client.post(f"/api/v1/tool-operations/{op_b}/resolve", json={"outcome": "not_executed"}, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "failed"
    r = await client.post(f"/api/v1/tool-operations/{op_b}/resolve", json={"outcome": "completed"}, headers=headers)
    assert r.status_code == 409  # only uncertain operations can be resolved

    calls = tool.calls
    a = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert a.success and a.replayed and "confirmed" in a.output and tool.calls == calls
    b = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "b"})
    assert b.success and not b.replayed and tool.calls == calls + 1


async def test_keys_are_scoped_to_user_and_run(independent_session, owner):
    uid, run_id = owner
    other_uid = await _user(independent_session, "idem_other")
    other_run = await _run(independent_session, other_uid)
    second_run = await _run(independent_session, uid)
    world = ExternalSystem()
    tool = FakeTool(world)
    await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    # Same step id, tool and arguments in another user's run, and in another
    # run of the same user: separate operations, never a replay of the first.
    o = await _executor(tool, other_uid, other_run).execute("fake_post", {"item": "a"})
    s = await _executor(tool, uid, second_run).execute("fake_post", {"item": "a"})
    assert not o.replayed and not s.replayed and len(world.effects) == 3
    # A forged scope pointing at the first run under another user still
    # derives its own key and cannot read the first result.
    f = await _executor(tool, other_uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert not f.replayed and f.output != "done a #1"
    rows = await _rows(independent_session)
    assert len({r.operation_key for r in rows}) == 4


async def test_scope_mismatch_on_a_key_fails_closed(independent_session, owner):
    uid, run_id = owner
    tool = FakeTool(ExternalSystem())
    await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    other_uid = await _user(independent_session, "idem_forger")
    await independent_session.execute(text("UPDATE tool_operations SET user_id = :u"), {"u": other_uid})
    await independent_session.commit()
    out = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert not out.success and out.operation_status == "conflict" and tool.calls == 1


# --- approvals and cancellation -------------------------------------------------------------


async def test_replay_needs_no_new_approval_and_denial_records_nothing(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    tool = FakeTool(world, requires_approval=True)
    answers = [False, True]
    asked: list[dict] = []

    async def gate(t, shown):
        asked.append(shown)
        return answers.pop(0), "decided"

    denied = await _executor(tool, uid, run_id, gate=gate).execute("fake_post", {"item": "a"})
    assert not denied.success and "did not approve" in denied.output and tool.calls == 0
    assert await _rows(independent_session) == []  # nothing ran, nothing recorded

    approved = await _executor(tool, uid, run_id, gate=gate).execute("fake_post", {"item": "a"})
    assert approved.success and len(asked) == 2
    replay = await _executor(tool, uid, run_id, attempt=1, gate=gate).execute("fake_post", {"item": "a"})
    assert replay.replayed and len(asked) == 2 and tool.calls == 1  # no new approval request

    no_gate = await _executor(FakeTool(world, tool_id="fake_post", requires_approval=True), uid, run_id,
                              step="s2").execute("fake_post", {"item": "a"})
    assert not no_gate.success and "not available" in no_gate.output  # gate still enforced for new calls


async def test_cancellation_mid_call(independent_session, owner):
    uid, run_id = owner
    world = ExternalSystem()
    external = FakeTool(world)
    external.execution_timeout = 5.0
    external.block = asyncio.Event()
    task = asyncio.create_task(_executor(external, uid, run_id).execute("fake_post", {"item": "a"}))
    await external.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    repeatable = FakeTool(world, tool_id="fake_write", effect=SideEffect.repeatable)
    repeatable.execution_timeout = 5.0
    repeatable.block = asyncio.Event()
    task = asyncio.create_task(_executor(repeatable, uid, run_id).execute("fake_write", {"item": "b"}))
    await repeatable.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows = {r.tool_id: r.status for r in await _rows(independent_session)}
    assert rows == {"fake_post": "uncertain", "fake_write": "failed"}

    repeatable.block = None
    again = await _executor(repeatable, uid, run_id, attempt=1).execute("fake_write", {"item": "b"})
    assert again.success
    held = await _executor(external, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert held.operation_status == "uncertain" and external.calls == 1


async def test_newer_attempt_owns_the_operation(independent_session, owner):
    uid, run_id = owner
    tool = FakeTool(ExternalSystem())
    await _executor(tool, uid, run_id, attempt=2).execute("fake_post", {"item": "a"})
    stale = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert not stale.success and stale.operation_status == "superseded" and tool.calls == 1


# --- read-only tools are unaffected ----------------------------------------------------------


async def test_read_only_tools_are_not_recorded(independent_session, owner):
    uid, run_id = owner
    calculator = CalculatorTool()
    ledger = OperationLedger(OperationScope(user_id=uid, attempt=0, workflow_run_id=run_id), "s1")
    with_ledger = ToolExecutor(Registry(calculator), context=ToolContext(user_id=uid, operations=ledger))
    without = ToolExecutor(Registry(calculator))
    a = await with_ledger.execute("calculator", {"expression": "2+3"})
    b = await without.execute("calculator", {"expression": "2+3"})
    assert a.success and a.output == b.output and a.operation_status is None
    assert await _rows(independent_session) == []


def test_operation_scope_requires_exactly_one_scope():
    with pytest.raises(ValueError):
        OperationScope(user_id=1, attempt=0)
    with pytest.raises(ValueError):
        OperationScope(user_id=1, attempt=0, workflow_run_id=1, execution_id=1)


# --- end to end: a goal run recovered by the real worker path ----------------------------------


def _step_fake(tool: "FakeTool", *, kill_after_tool=False, fail_after_tool=0, **kw):
    from app.clients.llm.base import LLMUsage
    from app.core.exceptions import ProviderError
    from tests.integration.test_goal_execution_reliability import ScriptFake

    class ToolStepFake(ScriptFake):
        """The 'Write from' step calls the side-effecting tool through the
        agent's own ToolContext (and so its ledger), then optionally dies
        or hits a provider error before it can finish."""

        def __init__(self):
            super().__init__(**kw)
            self.kill_after_tool = kill_after_tool
            self.fail_after_tool = fail_after_tool
            self.tool_outputs: list[str] = []

        async def respond(self, agent, history, registry, model=None, on_tool_call=None):
            task = history[0]["content"].split("--- Your task ---\n")[-1]
            if not task.startswith("Write from"):
                return await super().respond(agent, history, registry, model, on_tool_call)
            executor = ToolExecutor(Registry(tool), context=agent._tool_context, approval_gate=agent._approval_gate)
            result = await executor.execute(tool.id, {"item": "report"})
            self.tool_outputs.append(result.output)
            if self.kill_after_tool:
                self.kill_after_tool = False
                raise WorkerKilled()
            if self.fail_after_tool:
                self.fail_after_tool -= 1
                raise ProviderError("provider down after the tool ran")
            return f"wrote: {result.output}", LLMUsage(10, 5, 15)

    return ToolStepFake()


async def test_goal_step_crash_after_side_effect_is_recovered_without_repeating_it(
    independent_session_client, independent_session, monkeypatch
):
    from app.core.config import get_settings
    from app.workers.jobs import recover_stale_jobs, run_job
    from tests.integration.test_goal_execution_reliability import _age
    from tests.integration.test_goal_runs import _get, _start, scripted

    monkeypatch.setattr(get_settings(), "goal_verification_enabled", False)
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "idem_goal")
    run, job_id = await _start(client, session, headers)
    world = ExternalSystem()
    tool = FakeTool(world)

    with scripted(_step_fake(tool, kill_after_tool=True)), pytest.raises(WorkerKilled):
        await run_job(job_id)
    assert len(world.effects) == 1
    await _age(session, job_id)
    assert await recover_stale_jobs() == 1

    fake = _step_fake(tool)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed" and done["attempt"] == 1
    assert len(world.effects) == 1 and tool.calls == 1  # the side effect was not repeated
    assert fake.tool_outputs == ["done report #1"]
    write = done["step_results"][1]
    assert write["replayed_operations"] == 1 and "done report #1" in write["output"]
    (replayed,) = [d for d in done["decisions"] if d["kind"] == "operations_replayed"]
    assert replayed["step"] == write["id"] and replayed["tools"] == ["fake_post"]
    rows = await _rows(session)
    assert [(r.workflow_run_id, r.status, r.attempt) for r in rows] == [(run["id"], "completed", 0)]


async def test_goal_step_provider_retry_reuses_the_completed_operation(
    independent_session_client, independent_session, monkeypatch
):
    from app.core.config import get_settings
    from app.workers.jobs import run_job
    from tests.integration.test_goal_execution_reliability import _plan
    from tests.integration.test_goal_runs import _get, _start, scripted

    monkeypatch.setattr(get_settings(), "goal_verification_enabled", False)
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "idem_retry")
    plan = _plan({"id": "write", "prompt": "Write from {{input}}", "retries": 1})
    run, job_id = await _start(client, session, headers)
    world = ExternalSystem()
    tool = FakeTool(world)
    fake = _step_fake(tool, fail_after_tool=1, plans=[plan])
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed", done
    assert len(world.effects) == 1 and tool.calls == 1
    assert fake.tool_outputs == ["done report #1", "done report #1"]
    assert "step_retry" in [d["kind"] for d in done["decisions"]]


async def test_goal_step_uncertain_operation_is_reported_on_the_run(
    independent_session_client, independent_session, monkeypatch
):
    from app.core.config import get_settings
    from app.workers.jobs import recover_stale_jobs, run_job
    from tests.integration.test_goal_execution_reliability import _age
    from tests.integration.test_goal_runs import _get, _start, scripted

    monkeypatch.setattr(get_settings(), "goal_verification_enabled", False)
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "idem_uncertain")
    run, job_id = await _start(client, session, headers)
    world = ExternalSystem()
    tool = FakeTool(world)
    tool.die_after_effect = True  # dies inside the call: no result recorded

    with scripted(_step_fake(tool)), pytest.raises(WorkerKilled):
        await run_job(job_id)
    await _age(session, job_id)
    assert await recover_stale_jobs() == 1
    fake = _step_fake(tool)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _get(client, headers, run["id"])
    assert len(world.effects) == 1 and tool.calls == 1
    assert "UNCERTAIN" in fake.tool_outputs[0]
    (entry,) = [d for d in done["decisions"] if d["kind"] == "operation_uncertain"]
    listed = (await client.get(f"/api/v1/tool-operations?workflow_run_id={run['id']}", headers=headers)).json()
    assert [o["id"] for o in listed] == entry["operations"] and listed[0]["status"] == "uncertain"
    assert done["step_results"][1]["uncertain_operations"] == entry["operations"]


async def test_sealed_results_survive_secret_rotation(independent_session, owner, monkeypatch):
    from app.core.config import get_settings
    from app.maintenance import rotate_secrets

    uid, run_id = owner
    tool = FakeTool(ExternalSystem())
    await _executor(tool, uid, run_id).execute("fake_post", {"item": "a"})
    settings = get_settings()
    old = settings.app_secret_key
    monkeypatch.setattr(settings, "app_secret_key", "r" * 48)
    monkeypatch.setattr(settings, "app_secret_key_previous", old)
    assert (await rotate_secrets.rotate_all(apply=True))["tool_operations"]["rotated"] == 1
    monkeypatch.setattr(settings, "app_secret_key_previous", "")  # the old key is gone
    replay = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert replay.replayed and replay.output == "done a #1" and tool.calls == 1
