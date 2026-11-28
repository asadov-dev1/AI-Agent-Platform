#!/usr/bin/env python3
"""Reproducible SSE delivery-latency benchmark (isolated E2E stack only).

Holds one real SSE connection (GET .../messages/stream) open and sends N
sequential chat messages. For each message it measures, on the client:

* first_text_ms -- POST sent -> first reply text received over SSE (the
                   first ``reply_delta``, or the completed
                   ``message_update`` when the worker does not stream)
* reply_ms      -- POST sent -> completed ``message_update`` received
* event_lag_ms  -- per durable event: received over SSE minus the event's
                   own ``created_at`` (PostgreSQL clock; same host, so the
                   clocks agree), i.e. commit -> delivery

Refuses anything but a loopback API that is not the live port 8001.

    scripts/e2e_stack.sh up
    . scripts/e2e_env.sh
    .venv/bin/python scripts/bench_sse_latency.py --n 20
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import statistics
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx


def _pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


def _epoch(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:  # naive timestamps are UTC in this schema
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _reader(api: str, token: str, conv: int, out: queue.Queue, stop: threading.Event) -> None:
    """Reads SSE frames, reconnecting with the cursor when the server ends
    a stream (bounded lifetime), and queues (receive_epoch, event, data)."""
    cursor = None
    with httpx.Client(base_url=api, timeout=None) as client:
        while not stop.is_set():
            params = {"cursor": cursor} if cursor else {}
            with client.stream("GET", f"/api/v1/conversations/{conv}/messages/stream",
                               headers={"Authorization": f"Bearer {token}"}, params=params) as resp:
                event, data, frame_id = "message", [], None
                for line in resp.iter_lines():
                    if stop.is_set():
                        return
                    if line == "":
                        if data:
                            out.put((time.time(), event, "\n".join(data)))
                            if frame_id:
                                cursor = frame_id
                        event, data, frame_id = "message", [], None
                    elif line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif line.startswith("id:"):
                        frame_id = line[3:].strip()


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

    frames: queue.Queue = queue.Queue()
    stop = threading.Event()
    threading.Thread(target=_reader, args=(args.api, tok, conv, frames, stop), daemon=True).start()
    while True:  # wait until the stream is open
        _t, event, _d = frames.get(timeout=10)
        if event == "stream_ready":
            break

    first_text_ms, reply_ms, lag_ms = [], [], []
    by_type: dict[str, list[float]] = {}
    for i in range(args.n):
        while True:
            t0 = time.time()
            r = c.post(f"/api/v1/conversations/{conv}/messages", json={"content": f"hello {i}"})
            if r.status_code != 429:
                break
            time.sleep(float(r.headers.get("Retry-After", "5")))  # untimed: rate limit is a control
        r.raise_for_status()
        mid = r.json()["id"]
        first_text = None
        deadline = time.time() + 60
        while True:
            try:
                received, event, raw = frames.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                print(f"message {mid}: no completion over SSE", file=sys.stderr)
                return 1
            data = json.loads(raw)
            if data.get("execution_id") == mid and "sequence" in data and data.get("created_at"):
                if event != "message_update":
                    lag_ms.append((received - _epoch(data["created_at"])) * 1000)
                    by_type.setdefault(event, []).append(lag_ms[-1])
            if event == "reply_delta" and data.get("execution_id") == mid and first_text is None:
                first_text = (received - t0) * 1000
            if event == "message_update" and data.get("id") == mid and data.get("status") != "pending":
                if data.get("status") != "completed":
                    print(f"message {mid} ended {data.get('status')}", file=sys.stderr)
                    return 1
                reply_ms.append((received - t0) * 1000)
                first_text_ms.append(first_text if first_text is not None else reply_ms[-1])
                break
    stop.set()

    print(f"n={args.n} events={len(lag_ms)}")
    for name, vals in (("first_text_ms", first_text_ms), ("reply_ms", reply_ms), ("event_lag_ms", lag_ms)):
        print(f"{name:13s} p50={statistics.median(vals):8.1f} p95={_pct(vals, 95):8.1f} "
              f"max={max(vals):8.1f} mean={statistics.fmean(vals):8.1f}")
    # created_at is PostgreSQL now(): the START of the writing transaction,
    # so events written at the end of a long transaction (the POST's own
    # execution_queued / agent_selected) show that transaction's duration.
    for event, vals in sorted(by_type.items()):
        print(f"  lag {event:20s} n={len(vals):4d} p50={statistics.median(vals):8.1f} "
              f"p95={_pct(vals, 95):8.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
