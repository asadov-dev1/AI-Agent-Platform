"""Concurrent write/read probe for migration lock measurement (DISPOSABLE databases only).

    python write_probe.py <postgres-dsn> <stop-file> <out.json>

One connection per hot table, each doing a single-row write (or read) every
50 ms in autocommit, like request traffic. Records, per probe, the worst latency
and how many operations took over 1 s, until <stop-file> exists. The database
must be named drill*.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import asyncpg

PROBES = {
    # login path: new refresh token + audit row
    "refresh_tokens.insert": "insert into refresh_tokens (user_id, token_hash, token_family_id, expires_at) "
                             "values ((select min(id) from users), md5(random()::text)||md5(random()::text), "
                             "md5(random()::text), now() + interval '1 day')",
    "audit_logs.insert": "insert into audit_logs (action, outcome) values ('probe', 'success')",
    "refresh_tokens.select": "select 1 from refresh_tokens where id = (select min(id) from refresh_tokens)",
    "memories.update": "update memories set last_accessed_at = now() where id = (select min(id) from memories)",
    "project_files.update": "update project_files set processed_at = now() where id = (select min(id) from project_files)",
    "workspaces.update": "update workspaces set updated_at = now() where id = (select min(id) from workspaces)",
    "workflows.update": "update workflows set updated_at = now() where id = (select min(id) from workflows)",
    "workflow_runs.update": "update workflow_runs set output = 'p' where id = (select min(id) from workflow_runs)",
    "tool_approvals.update": "update tool_approvals set reason = 'p' where id = (select min(id) from tool_approvals)",
    "sandboxes.update": "update sandboxes set updated_at = now() where id = (select min(id) from sandboxes)",
    "messages.insert": "insert into messages (conversation_id, role, content, status) "
                       "values ((select min(id) from conversations), 'user', 'probe', 'completed')",
}


async def probe(dsn: str, name: str, sql: str, stop: str, res: dict) -> None:
    conn = await asyncpg.connect(dsn)
    await conn.execute("set lock_timeout = 0; set statement_timeout = 0")
    r = res[name] = {"ops": 0, "max_ms": 0.0, "over_1s": 0, "errors": 0}
    try:
        while not os.path.exists(stop):
            t0 = time.monotonic()
            try:
                await conn.execute(sql)
            except Exception:
                r["errors"] += 1
            ms = (time.monotonic() - t0) * 1000
            r["ops"] += 1
            r["max_ms"] = max(r["max_ms"], round(ms, 1))
            r["over_1s"] += ms > 1000
            await asyncio.sleep(0.05)
    finally:
        await conn.close()


async def main() -> None:
    dsn, stop, out = sys.argv[1:4]
    if not dsn.rsplit("/", 1)[-1].startswith("drill"):
        raise SystemExit("write_probe: refusing a non-drill database")
    res: dict = {}
    await asyncio.gather(*(probe(dsn, n, s, stop, res) for n, s in PROBES.items()))
    with open(out, "w") as fh:
        json.dump(res, fh, indent=1, sort_keys=True)


if __name__ == "__main__":
    asyncio.run(main())
