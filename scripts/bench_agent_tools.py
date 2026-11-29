"""Agent tool-execution benchmark (disposable test database only).

Measures, in-process against real PostgreSQL with a scripted LLM provider
(no network, no external side effects):

* executor dispatch overhead (ToolExecutor.execute minus the tool itself);
* tool execution duration for representative tools;
* agent task completion time through the real chat worker
  (``_process_chat_message_async``), a 2-round multi-tool task;
* memory-recall overhead inside those tasks (``recall_for_prompt``);
* tool failure / retry-replay rates from the tool metrics.

Nothing leaves the host: the LLM provider is scripted, the embedding client
is replaced with the deterministic local embedder of the memory evaluation
(tests/memory_eval/embedder.py), and OpenRouterClient's transport is blocked
outright -- the same isolation the pytest suite enforces.

Usage -- on the isolated E2E database, like the other benches (refuses any
database not named ``aiagent_e2e``; never the live or the pytest database):

    . scripts/e2e_env.sh && .venv/bin/python scripts/bench_agent_tools.py [--tasks 40]
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def _summary(values_s: list[float]) -> dict:
    ms = [v * 1000 for v in values_s]
    return {
        "n": len(ms),
        "p50_ms": round(statistics.median(ms), 3),
        "p95_ms": round(_pct(ms, 0.95), 3),
        "max_ms": round(max(ms), 3),
    }


async def main(tasks: int) -> dict:
    url = os.environ.get("DATABASE_URL", "")
    if url.rsplit("/", 1)[-1].split("?")[0] != "aiagent_e2e":
        raise SystemExit("refusing to run: DATABASE_URL must point at aiagent_e2e (. scripts/e2e_env.sh)")

    from app.clients.embedding_client import EmbeddingClient
    from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
    from app.clients.llm.openrouter_client import OpenRouterClient
    from tests.memory_eval.embedder import embed_text

    async def local_embed(self, value):
        return embed_text(value)

    async def blocked(*args, **kwargs):
        raise RuntimeError("benchmark must not contact the LLM provider")

    # No network: installed for the whole run, before anything can embed.
    EmbeddingClient.embed = local_embed
    OpenRouterClient._post = blocked
    OpenRouterClient._stream = blocked
    from app.core.metrics import TOOL_CALLS
    from app.database.session import get_session_factory
    from app.services.memory_service import MemoryService
    from app.tools.base import ToolContext
    from app.tools.executor import ToolExecutor
    from app.tools.registry import ToolRegistry
    from app.workers import tasks as tasks_module
    from tests.execution_fixtures import (
        create_conversation,
        create_pending_execution,
        create_user,
    )

    registry = ToolRegistry()
    factory = get_session_factory()
    stamp = int(time.time())
    result: dict = {}

    async with factory() as session:
        user = await create_user(session, f"bench_tools_{stamp}")
        for i in range(30):
            await MemoryService(session).save(user.id, f"Benchmark fact {i}: project codename is ORBIT-{i}", kind="fact")
        await session.commit()
    context = ToolContext(user_id=user.id)

    # 1. Dispatch overhead and tool duration.
    executor = ToolExecutor(registry, context=context)
    calculator = registry.get("calculator")
    for tool_id, args, n in (
        ("calculator", {"expression": "(17 * 23) / 7 + 2 ** 10"}, 2000),
        ("current_datetime", {}, 2000),
        ("memory_search", {"query": "project codename ORBIT"}, 100),
    ):
        tool = registry.get(tool_id)
        through, direct = [], []
        for _ in range(n):
            t = time.perf_counter()
            r = await executor.execute(tool_id, args)
            through.append(time.perf_counter() - t)
            assert r.success, r.output
            t = time.perf_counter()
            await (tool.execute(args, context) if tool.needs_context else tool.execute(args))
            direct.append(time.perf_counter() - t)
        result[f"tool:{tool_id}"] = {
            "via_executor": _summary(through),
            "direct": _summary(direct),
            "dispatch_overhead_p50_ms": round((statistics.median(through) - statistics.median(direct)) * 1000, 4),
        }
    assert calculator is not None

    # 2. Agent task completion through the real worker.
    class Provider:
        def __init__(self):
            self.round = 0

    recall_times: list[float] = []
    real_recall = MemoryService.recall_for_prompt

    async def timed_recall(self, *a, **kw):
        t = time.perf_counter()
        try:
            return await real_recall(self, *a, **kw)
        finally:
            recall_times.append(time.perf_counter() - t)

    async def complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
        rounds = sum(1 for m in messages if m.get("role") == "assistant" and m.get("tool_calls"))
        if rounds == 0:
            return LLMToolResponse(tool_calls=[
                ToolCall(id="a", tool_id="calculator", arguments={"expression": "6 * 7"}),
                ToolCall(id="b", tool_id="memory_search", arguments={"query": "project codename"}),
            ]), LLMUsage(1, 1, 2)
        if rounds == 1:
            return LLMToolResponse(tool_calls=[
                ToolCall(id="c", tool_id="current_datetime", arguments={}),
                ToolCall(id="d", tool_id="calculator", arguments={"expression": "1 / 0"}),  # a failing call
            ]), LLMUsage(1, 1, 2)
        return LLMToolResponse(content="done"), LLMUsage(1, 1, 2)

    async def complete(self, messages, temperature=None, model=None, max_tokens=None, on_text=None):
        return "done", LLMUsage(1, 1, 2)

    def counts():
        return {
            outcome: sum(
                TOOL_CALLS.labels(t, outcome)._value.get()
                for t in ("calculator", "current_datetime", "memory_search")
            )
            for outcome in ("ok", "failed", "timeout", "error", "replayed")
        }

    before = counts()
    settings = tasks_module.get_settings()
    durations: list[float] = []
    statuses: dict[str, int] = {}
    client = tasks_module.OpenRouterClient
    with patch.object(settings, "enable_self_review", False), \
            patch.object(client, "complete_with_tools", new=complete_with_tools), \
            patch.object(client, "complete", new=complete), \
            patch.object(MemoryService, "recall_for_prompt", new=timed_recall):
        for _ in range(tasks):
            async with factory() as session:
                from app.domain.users.models import User

                owner = await session.get(User, user.id)
                conversation_id = await create_conversation(session, owner)
                execution_id = await create_pending_execution(session, owner, conversation_id)
            t = time.perf_counter()
            await tasks_module._process_chat_message_async(execution_id)
            durations.append(time.perf_counter() - t)
            async with factory() as session:
                from app.repositories.execution_repository import ExecutionRepository

                status = (await ExecutionRepository(session).get_fresh(execution_id)).status
            statuses[status] = statuses.get(status, 0) + 1
    after = counts()
    delta = {k: after[k] - before[k] for k in after}
    total_calls = sum(delta.values())
    result["agent_task"] = {
        "completion": _summary(durations),
        "statuses": statuses,
        "memory_recall": _summary(recall_times),
        "memory_recall_share_of_task_p50": round(statistics.median(recall_times) / statistics.median(durations), 4),
        "tool_outcomes": delta,
        "tool_failure_rate": round((delta["failed"] + delta["timeout"] + delta["error"]) / total_calls, 4),
        "replay_rate": round(delta["replayed"] / total_calls, 4),
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", type=int, default=40)
    print(json.dumps(asyncio.run(main(parser.parse_args().tasks)), indent=2))
