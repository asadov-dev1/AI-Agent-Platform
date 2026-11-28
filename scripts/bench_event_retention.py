#!/usr/bin/env python3
"""Measures execution-event retention on a synthetic history.

Creates a THROWAWAY database next to DATABASE_URL's server
(``aiagent_retbench_<random>``), migrates it to head, fills it with
``--executions`` finished executions (``--deltas`` reply_delta rows plus 6
lifecycle rows each, the measured shape of a streamed reply) and some open
ones, then reports:

* hot-path latency of the SSE poll / history page queries (the union
  reads) before and after archiving;
* retention pass throughput (rows/s) and batch durations;
* table sizes before/after.

Refuses unless DATABASE_URL names ``aiagent_test`` (the isolated setup:
``. scripts/testenv.sh``). The scratch database is always dropped.

    . scripts/testenv.sh && .venv/bin/python scripts/bench_event_retention.py
"""
import argparse
import asyncio
import os
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executions", type=int, default=5000)
    parser.add_argument("--deltas", type=int, default=50)
    parser.add_argument("--open", type=int, default=200)
    parser.add_argument("--samples", type=int, default=200)
    args = parser.parse_args()

    url = os.environ.get("DATABASE_URL", "")
    if not url.rsplit("?", 1)[0].endswith("/aiagent_test"):
        print("refusing: DATABASE_URL must point at aiagent_test (. scripts/testenv.sh)", file=sys.stderr)
        return 2
    scratch = f"aiagent_retbench_{uuid.uuid4().hex[:8]}"
    base = url.rsplit("/", 1)[0]
    os.environ["DATABASE_URL"] = f"{base}/{scratch}"
    plain = lambda db: f"{base}/{db}".replace("postgresql+asyncpg://", "postgresql://")  # noqa: E731

    import asyncpg

    async def admin(sql):
        conn = await asyncpg.connect(plain("aiagent_test"))
        try:
            await conn.execute(sql)
        finally:
            await conn.close()

    asyncio.run(admin(f'CREATE DATABASE "{scratch}"'))
    try:
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=REPO, check=True,
                       capture_output=True, env=dict(os.environ))
        asyncio.run(_bench(plain(scratch), args))
    finally:
        asyncio.run(admin(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
    return 0


async def _bench(dsn: str, args) -> None:
    import asyncpg
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from app.core.config import get_settings
    from app.repositories.execution_event_repository import ExecutionEventRepository
    from app.services.execution_event_retention import run_retention_pass

    n, d, n_open = args.executions, args.deltas, args.open
    conn = await asyncpg.connect(dsn)
    t0 = time.monotonic()
    await conn.execute("INSERT INTO users (id, username, password_hash, is_active) VALUES (1,'bench','x',true)")
    await conn.execute("INSERT INTO conversations (id, user_id) SELECT g, 1 FROM generate_series(1, 100) g")
    total = n + n_open
    await conn.execute(f"""
        INSERT INTO messages (id, conversation_id, role, content, status)
        SELECT g, 1 + g % 100, 'assistant', 'reply', 'completed' FROM generate_series(1, {total}) g""")
    # Finished executions spread over the last 90 days; the last n_open are running.
    await conn.execute(f"""
        INSERT INTO executions (id, conversation_id, user_id, status, created_at, completed_at)
        SELECT g, 1 + g % 100, 1,
               CASE WHEN g > {n} THEN 'running' ELSE 'completed' END,
               now() - make_interval(secs => ({n} - least(g, {n})) * 90 * 86400.0 / {n}),
               CASE WHEN g > {n} THEN NULL
                    ELSE now() - make_interval(secs => ({n} - g) * 90 * 86400.0 / {n}) END
        FROM generate_series(1, {total}) g""")
    lifecycle = ["execution_queued", "agent_selected", "execution_started"]
    await conn.execute(f"""
        INSERT INTO execution_events (execution_id, sequence, event_type, payload, created_at)
        SELECT e, s,
          CASE WHEN s <= 3 THEN (ARRAY{lifecycle!r})[s]
               WHEN s <= 3 + {d} THEN 'reply_delta'
               WHEN s = 4 + {d} THEN 'message_update'
               WHEN s = 5 + {d} THEN 'tool_completed'
               ELSE 'execution_completed' END,
          CASE WHEN s > 3 AND s <= 3 + {d}
               THEN jsonb_build_object('segment','abcd1234abcd1234','offset',s*12,'text','some streamed words ')
               ELSE jsonb_build_object('execution_id', e, 'agent_id','general_agent','model','deepseek/deepseek-chat') END,
          now()
        FROM generate_series(1, {total}) e, generate_series(1, {d} + 6) s""")
    await conn.execute("ANALYZE")
    rows = await conn.fetchval("SELECT count(*) FROM execution_events")
    print(f"seeded {rows} events for {total} executions ({n_open} open) in {time.monotonic()-t0:.1f}s")

    async def sizes(label):
        r = await conn.fetchrow("""SELECT pg_total_relation_size('execution_events') hot,
                                          pg_total_relation_size('execution_events_archive') arch,
                                          (SELECT count(*) FROM execution_events) hot_rows,
                                          (SELECT count(*) FROM execution_events_archive) arch_rows""")
        print(f"{label}: hot {r['hot_rows']} rows / {r['hot']/1e6:.1f} MB; archive {r['arch_rows']} rows / {r['arch']/1e6:.1f} MB")

    engine = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://"))
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def hot_paths(label):
        open_ids = list(range(n + 1, n + 1 + min(10, n_open)))
        old_ids = [1, 2, 3]
        timings = {"sse_poll_open(10 exec)": [], "history_page(archived exec)": [], "history_page(open exec)": []}
        async with factory() as s:
            repo = ExecutionEventRepository(s)
            for _ in range(args.samples):
                t = time.perf_counter()
                await repo.list_after_cursors({i: 2 for i in open_ids}, limit=200)
                timings["sse_poll_open(10 exec)"].append(time.perf_counter() - t)
                t = time.perf_counter()
                await repo.list_owned_page(old_ids[0], 1, after_sequence=0, limit=100)
                timings["history_page(archived exec)"].append(time.perf_counter() - t)
                t = time.perf_counter()
                await repo.list_owned_page(open_ids[0], 1, after_sequence=0, limit=100)
                timings["history_page(open exec)"].append(time.perf_counter() - t)
        live_only = ("SELECT event_id, execution_id, sequence, event_type, payload, created_at FROM execution_events "
                     "WHERE execution_id = ANY($1::int[]) AND sequence > 2 ORDER BY execution_id, sequence LIMIT 200")
        union = ("SELECT * FROM (SELECT event_id, execution_id, sequence, event_type, payload, created_at FROM execution_events "
                 "UNION ALL SELECT event_id, execution_id, sequence, event_type, payload, created_at FROM execution_events_archive) l "
                 "WHERE execution_id = ANY($1::int[]) AND sequence > 2 ORDER BY execution_id, sequence LIMIT 200")
        for name, sql in (("raw live-only poll(10 exec)", live_only), ("raw union poll(10 exec)", union)):
            timings[name] = []
            for _ in range(args.samples):
                t = time.perf_counter()
                await conn.fetch(sql, open_ids)
                timings[name].append(time.perf_counter() - t)
        for k, v in timings.items():
            v.sort()
            print(f"  {label:7} {k:28} p50 {statistics.median(v)*1e3:6.2f} ms  p95 {v[int(len(v)*.95)]*1e3:6.2f} ms")

    await sizes("before")
    await hot_paths("before")

    settings = get_settings().model_copy(update={
        "execution_event_retention_batch_size": 200, "execution_event_retention_max_batches": 1000,
    })
    t = time.monotonic()
    report = await run_retention_pass(factory, settings, now=datetime.now(timezone.utc))
    took = time.monotonic() - t
    print(f"retention pass: {report.as_dict()}")
    moved = report.rows_archived + report.rows_compacted
    print(f"  {moved} rows in {took:.2f}s = {moved/took:,.0f} rows/s, {took/max(report.batches,1)*1e3:.0f} ms/batch")
    await conn.execute("VACUUM ANALYZE execution_events")
    await conn.execute("ANALYZE execution_events_archive")
    await sizes("after")
    await hot_paths("after")
    again = await run_retention_pass(factory, settings)
    print(f"second pass (idempotent): batches={again.batches} rows={again.rows_archived + again.rows_compacted}")
    plan = await conn.fetch("""EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF)
        SELECT * FROM (SELECT event_id, execution_id, sequence FROM execution_events
                       UNION ALL SELECT event_id, execution_id, sequence FROM execution_events_archive) l
        WHERE (execution_id = $1 AND sequence > 2) ORDER BY execution_id, sequence LIMIT 200""", n + 1)
    print("plan (SSE poll, one open execution):")
    for r in plan:
        print("   ", r[0])
    await engine.dispose()
    await conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
