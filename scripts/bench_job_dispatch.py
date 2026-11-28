#!/usr/bin/env python3
"""Reproducible background-job dispatch benchmark (isolated E2E stack only).

Enqueues N background jobs through the real API (POST /api/v1/memory/
consolidate: a cheap job) and reads each job's created_at -> started_at
from the isolated E2E database: outbox hand-off + broker + worker claim.
Refuses a non-loopback API, the live port 8001, and any database not
named aiagent_e2e.

    scripts/e2e_stack.sh up
    . scripts/e2e_env.sh
    .venv/bin/python scripts/bench_job_dispatch.py --n 20
"""
from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time
import uuid
from urllib.parse import urlparse

import asyncpg
import httpx


def _pct(values, p):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


async def _dispatch_ms(dsn: str, job_ids: list[int]) -> list[float]:
    conn = await asyncpg.connect(dsn)
    try:
        deadline = time.monotonic() + 60
        while True:
            rows = await conn.fetch(
                "SELECT id, EXTRACT(EPOCH FROM (started_at - created_at)) * 1000 AS ms "
                "FROM background_jobs WHERE id = ANY($1::int[]) AND started_at IS NOT NULL",
                job_ids,
            )
            if len(rows) == len(job_ids) or time.monotonic() > deadline:
                return [float(r["ms"]) for r in rows]
            await asyncio.sleep(0.2)
    finally:
        await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--api", default=os.environ.get("E2E_API_URL", "http://127.0.0.1:8110"))
    args = parser.parse_args()
    url = urlparse(args.api)
    dsn = os.environ.get("DATABASE_URL", "").replace("postgresql+asyncpg://", "postgresql://")
    if url.hostname not in ("127.0.0.1", "localhost") or url.port == 8001 or not dsn.endswith("/aiagent_e2e"):
        print("refusing: isolated loopback stack and aiagent_e2e only", file=sys.stderr)
        return 2

    c = httpx.Client(base_url=args.api, timeout=30)
    user, pw = f"bench_{uuid.uuid4().hex[:10]}", uuid.uuid4().hex
    c.post("/api/v1/auth/register", json={"username": user, "password": pw}).raise_for_status()
    tok = c.post("/api/v1/auth/login", json={"username": user, "password": pw}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {tok}"

    job_ids = []
    for _ in range(args.n):
        while True:
            r = c.post("/api/v1/memories/consolidate")
            if r.status_code != 429:
                break
            time.sleep(float(r.headers.get("Retry-After", "5")))  # untimed: rate limit is a control
        r.raise_for_status()
        job_ids.append(r.json()["job_id"])
        time.sleep(0.25)  # spread over Beat ticks instead of one burst
    ms = asyncio.run(_dispatch_ms(dsn, job_ids))
    if len(ms) != len(job_ids):
        print(f"only {len(ms)}/{len(job_ids)} jobs started", file=sys.stderr)
        return 1
    print(f"n={len(ms)} dispatch_ms p50={statistics.median(ms):8.1f} p95={_pct(ms, 95):8.1f} "
          f"max={max(ms):8.1f} mean={statistics.fmean(ms):8.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
