#!/usr/bin/env python3
"""Reproducible chat-path latency benchmark (isolated E2E stack only).

Measures, for N sequential chat messages against the deterministic LLM stub:

* post_ms      -- POST /conversations/{id}/messages round trip (persist,
                  Task Analyzer, routing, outbox commit)
* dispatch_ms  -- execution.created_at -> execution.started_at (server clock):
                  outbox hand-off + broker + worker claim
* complete_ms  -- client time from POST sent until the reply is completed
                  (polled every 20 ms)
* first_text_ms -- client time from POST sent until the first reply text is
                  readable: the first durable ``reply_delta`` event when the
                  worker streams, else the completed reply (polled every 20 ms)

Run once with the worker's LLM_STREAMING_ENABLED=false and once with it
true to compare; set E2E_LLM_STUB_TOKEN_DELAY / E2E_LLM_STUB_REPLY_REPEAT
on the stub to model generation speed and reply length.

Refuses anything but a loopback API that is not the live port 8001.

    scripts/e2e_stack.sh up
    . scripts/e2e_env.sh
    .venv/bin/python scripts/bench_chat_latency.py --n 20
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import urlparse

import httpx


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--api", default=os.environ.get("E2E_API_URL", "http://127.0.0.1:8110"))
    args = parser.parse_args()

    url = urlparse(args.api)
    if url.hostname not in ("127.0.0.1", "localhost") or url.port == 8001:
        print("refusing: benchmark runs only against the isolated loopback stack", file=sys.stderr)
        return 2

    c = httpx.Client(base_url=args.api, timeout=30)
    user, pw = f"bench_{uuid.uuid4().hex[:10]}", uuid.uuid4().hex
    c.post("/api/v1/auth/register", json={"username": user, "password": pw}).raise_for_status()
    tok = c.post("/api/v1/auth/login", json={"username": user, "password": pw}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {tok}"
    conv = c.post("/api/v1/conversations", json={"title": "bench"}).json()["id"]

    post_ms, dispatch_ms, complete_ms, first_text_ms = [], [], [], []
    for i in range(args.n):
        while True:
            t0 = time.perf_counter()
            r = c.post(f"/api/v1/conversations/{conv}/messages", json={"content": f"hello {i}"})
            if r.status_code != 429:
                break
            # The per-user chat rate limit is a security control: wait it
            # out (untimed) instead of loosening it for the benchmark.
            time.sleep(float(r.headers.get("Retry-After", "5")))
        r.raise_for_status()
        post_ms.append((time.perf_counter() - t0) * 1000)
        mid = r.json()["id"]
        deadline = time.monotonic() + 60
        first_text = None
        after = 0
        while True:
            if first_text is None:
                events = c.get(f"/api/v1/executions/{mid}/events",
                               params={"after_sequence": after, "limit": 200}).json()
                if events:
                    after = events[-1]["sequence"]
                if any(e["event_type"] in ("reply_delta", "message_update") for e in events):
                    first_text = (time.perf_counter() - t0) * 1000
            ex = c.get(f"/api/v1/executions/{mid}").json()
            if ex["status"] in ("completed", "failed", "cancelled", "timed_out"):
                break
            if time.monotonic() > deadline:
                print(f"message {mid} did not finish", file=sys.stderr)
                return 1
            time.sleep(0.02)
        complete_ms.append((time.perf_counter() - t0) * 1000)
        first_text_ms.append(first_text if first_text is not None else complete_ms[-1])
        if ex["status"] != "completed":
            print(f"message {mid} ended {ex['status']}", file=sys.stderr)
            return 1
        dispatch_ms.append((_ts(ex["started_at"]) - _ts(ex["created_at"])).total_seconds() * 1000)

    print(f"n={args.n}")
    for name, vals in (("post_ms", post_ms), ("dispatch_ms", dispatch_ms), ("first_text_ms", first_text_ms),
                       ("complete_ms", complete_ms)):
        print(f"{name:13s} p50={statistics.median(vals):8.1f} p95={_pct(vals, 95):8.1f} "
              f"max={max(vals):8.1f} mean={statistics.fmean(vals):8.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
