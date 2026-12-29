"""Promote one disposable account in the ISOLATED E2E database to superadmin.

Run through ``scripts/e2e_seed_superadmin.sh`` (host E2E stack, or the
disposable image stack via ``E2E_IMAGE_STACK_PROJECT``).

The API deliberately cannot grant ``superadmin`` over HTTP, so this CLI
performs the single direct write needed for the Playwright Super Admin
smoke test. Guards (all must hold, or it exits 2):
  * DATABASE_URL names the ``aiagent_e2e`` database;
  * the username is an existing disposable ``pw_sa_*`` Playwright account.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _guard(username: str) -> str:
    db = urlparse(os.environ.get("DATABASE_URL", "").replace("+asyncpg", "")).path.lstrip("/")
    if db != "aiagent_e2e":
        sys.stderr.write("refusing: DATABASE_URL is not the aiagent_e2e database\n")
        sys.exit(2)
    if not username.startswith("pw_sa_") or len(username) > 64:
        sys.stderr.write("refusing: username must be a disposable pw_sa_* test account\n")
        sys.exit(2)
    return os.environ["DATABASE_URL"]


async def promote(username: str, db_url: str) -> None:
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(
                text("update users set role='superadmin' where username=:u"),
                {"u": username},
            )
            if result.rowcount != 1:
                sys.stderr.write(f"refusing: no account {username!r}\n")
                sys.exit(2)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    db_url = _guard(args.username)
    asyncio.run(promote(args.username, db_url))
    print(json.dumps({"username": args.username, "role": "superadmin"}))


if __name__ == "__main__":
    main()
