"""Seed one approved marketplace listing into the ISOLATED E2E database.

Run via ``scripts/e2e_stack.sh seed`` (which sources scripts/e2e_env.sh).
Publishing goes through the real API (publisher -> version -> submit ->
admin review); the only direct database write is promoting the seeding
admin account, which the API deliberately cannot do. Refuses to run unless
DATABASE_URL names ``aiagent_e2e`` and E2E_API_URL is a loopback URL that
is not the live API port. Idempotent: an existing listing is left alone.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import sys
from urllib.parse import urlparse

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

SLUG = "e2e-calc-helper"
LISTING_NAME = "E2E Calc Helper"
CAPS = ["tool:calculator"]
CONTENT = {"system_prompt": "You are a careful calculation helper agent.", "allowed_tool_ids": ["calculator"]}


def _guard() -> tuple[str, str]:
    db_url, api = os.environ.get("DATABASE_URL", ""), os.environ.get("E2E_API_URL", "")
    if urlparse(db_url.replace("+asyncpg", "")).path.lstrip("/") != "aiagent_e2e":
        sys.exit("refusing: DATABASE_URL is not the aiagent_e2e database")
    parsed = urlparse(api)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.port in {None, 8001}:
        sys.exit("refusing: E2E_API_URL must be a loopback URL on a non-live port")
    return db_url, api.rstrip("/")


async def _account(client: httpx.AsyncClient, prefix: str) -> tuple[str, dict]:
    username, password = f"{prefix}_{secrets.token_hex(4)}", secrets.token_urlsafe(16)
    r = await client.post("/api/v1/auth/register", json={"username": username, "password": password})
    r.raise_for_status()
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return username, {"Authorization": f"Bearer {r.json()['access_token']}"}


async def main() -> None:
    db_url, api = _guard()
    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as conn:
            if (await conn.execute(text("select 1 from marketplace_listings where slug=:s"), {"s": SLUG})).first():
                print(f"listing {SLUG} already seeded")
                return
        async with httpx.AsyncClient(base_url=api, timeout=30) as client:
            _, pub = await _account(client, "e2e_seed_pub")
            admin_name, admin = await _account(client, "e2e_seed_admin")
            async with engine.begin() as conn:
                await conn.execute(text("update users set role='admin' where username=:u"), {"u": admin_name})
            r = await client.post("/api/v1/publisher",
                                  json={"slug": f"e2e-pub-{secrets.token_hex(3)}", "display_name": "E2E Publisher"},
                                  headers=pub)
            r.raise_for_status()
            r = await client.post("/api/v1/publisher/listings", headers=pub, json={
                "kind": "agent", "slug": SLUG, "name": LISTING_NAME, "summary": "Seeded for browser tests",
                "category": "productivity", "tags": ["math"]})
            r.raise_for_status()
            lid = r.json()["id"]
            r = await client.post(f"/api/v1/publisher/listings/{lid}/versions", headers=pub,
                                  json={"version": "1.0.0", "capabilities": CAPS, "content": CONTENT})
            r.raise_for_status()
            vid = r.json()["id"]
            (await client.post(f"/api/v1/publisher/listings/{lid}/versions/{vid}/submit", headers=pub)).raise_for_status()
            (await client.post(f"/api/v1/admin/marketplace/versions/{vid}/review",
                               json={"approve": True}, headers=admin)).raise_for_status()
            print(f"seeded listing {SLUG} (id {lid})")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
