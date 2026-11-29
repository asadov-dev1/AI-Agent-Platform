"""Per-worker test resources for parallel runs (``pytest -n N``, pytest-xdist).

Serial runs are untouched: without ``PYTEST_XDIST_WORKER`` this module does
nothing, and the suite keeps using ``aiagent_test`` and Redis 14/15.

Under xdist each worker process ``gwK`` gets, before any application module
reads its settings (``apply()`` runs at the top of the conftests; xdist sets
``PYTEST_XDIST_WORKER`` before the worker builds its config):

* PostgreSQL: its own database ``aiagent_test_gwK`` on the same server,
  created on first use (serialized by an advisory lock) and brought to the
  Alembic head. Never dropped: ``DROP DATABASE`` forces a server-wide
  checkpoint, and keeping it makes the next run start in seconds.
* Migration tests: their own scratch database ``aiagent_migtest_gwK``
  (derived in migration_tests from the worker's DATABASE_URL).
* Redis: its own pair of indexes, ``2+2K`` (cache) and ``3+2K`` (broker),
  so ``FLUSHDB`` in one worker never empties another worker's data. The
  live stack uses 0/1, the E2E stack 12/13 and serial pytest 14/15, so at
  most 5 workers fit; more is refused rather than silently shared.
* Files: ``tmp_path`` is already per-test and per-worker.

Crash/interrupt recovery: a worker killed mid-test can leave committed rows
in its database. Every worker therefore empties the application tables the
per-test cleanup owns (tests/conftest.py ``_TEST_TABLES``) once at start-up,
only if any row is present, so the next run never sees an earlier run's data.
Reference rows seeded by migrations stay. The per-test fixtures already truncate around every
test that commits, and Redis indexes are flushed around every test.

Refuses unless DATABASE_URL names ``aiagent_test``: parallel isolation is
only defined relative to the isolated test database (scripts/testenv.sh,
CI), never a live one.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

REPO = Path(__file__).resolve().parents[1]
BASE_DB = "aiagent_test"
REDIS_FIRST_INDEX = 2
REDIS_LAST_INDEX = 11  # 12/13: E2E stack, 14/15: serial pytest
MAX_WORKERS = (REDIS_LAST_INDEX - REDIS_FIRST_INDEX + 1) // 2
_DONE_FLAG = "AIAGENT_TEST_WORKER_ISOLATED"
_CREATE_LOCK_KEY = 0x77726B72  # "wrkr": serializes CREATE DATABASE across workers


class WorkerIsolationError(RuntimeError):
    pass


def worker_id() -> str | None:
    return os.environ.get("PYTEST_XDIST_WORKER") or None


def _worker_index(worker: str) -> int:
    match = re.fullmatch(r"gw(\d+)", worker)
    if not match:
        raise WorkerIsolationError(f"unexpected xdist worker id {worker!r}")
    return int(match.group(1))


def _with_db(url: str, db: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + db))


def _with_redis_index(url: str, index: int) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("redis", "rediss"):
        raise WorkerIsolationError(f"unsupported Redis URL scheme {parts.scheme!r}")
    return urlunsplit(parts._replace(path=f"/{index}"))


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _ensure_database(base_url: str, db: str) -> None:
    import asyncpg

    admin = await asyncpg.connect(_plain(base_url))
    try:
        await admin.execute("SELECT pg_advisory_lock($1)", _CREATE_LOCK_KEY)
        try:
            if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", db):
                await admin.execute(f'CREATE DATABASE "{db}"')
        finally:
            await admin.execute("SELECT pg_advisory_unlock($1)", _CREATE_LOCK_KEY)
    finally:
        await admin.close()


def _migrate(url: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO, env={**os.environ, "DATABASE_URL": url},
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode != 0:
        raise WorkerIsolationError(
            f"alembic upgrade head failed for the worker database:\n{result.stderr[-3000:]}"
        )


async def _empty_tables(url: str, tables: tuple[str, ...]) -> None:
    import asyncpg

    conn = await asyncpg.connect(_plain(url))
    try:
        assert re.fullmatch(rf"{BASE_DB}_gw\d+", await conn.fetchval("SELECT current_database()"))
        occupied = await conn.fetchval(
            "SELECT " + " OR ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables)
        )
        if occupied:
            await conn.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
    finally:
        await conn.close()


def empty_leftover_rows(tables: tuple[str, ...]) -> None:
    """Remove rows a crashed or interrupted earlier run left in this worker's
    database: the same tables the per-test cleanup truncates (reference rows
    seeded by migrations, such as plans, stay). No-op when serial or empty."""
    if worker_id() is None or os.environ.get(_DONE_FLAG) != worker_id():
        return
    asyncio.run(_empty_tables(os.environ["DATABASE_URL"], tables))


def apply() -> None:
    """Point this xdist worker at its own resources. Idempotent; no-op when serial."""
    worker = worker_id()
    if worker is None or os.environ.get(_DONE_FLAG) == worker:
        return
    index = _worker_index(worker)
    if index >= MAX_WORKERS:
        raise WorkerIsolationError(
            f"worker {worker}: at most {MAX_WORKERS} parallel workers have isolated "
            f"Redis indexes ({REDIS_FIRST_INDEX}-{REDIS_LAST_INDEX}); use -n {MAX_WORKERS} or fewer"
        )

    base_url = os.environ.get("DATABASE_URL", "")
    if urlsplit(base_url).path != "/" + BASE_DB:
        raise WorkerIsolationError(
            f"parallel runs need DATABASE_URL pointing at the isolated {BASE_DB!r} "
            "database (. scripts/testenv.sh); refusing to derive worker databases from another one"
        )
    db = f"{BASE_DB}_{worker}"
    url = _with_db(base_url, db)
    redis_url = _with_redis_index(os.environ["REDIS_URL"], REDIS_FIRST_INDEX + 2 * index)
    broker_url = _with_redis_index(os.environ["CELERY_BROKER_URL"], REDIS_FIRST_INDEX + 2 * index + 1)

    asyncio.run(_ensure_database(base_url, db))
    _migrate(url)

    os.environ["DATABASE_URL"] = url
    os.environ["REDIS_URL"] = redis_url
    os.environ["CELERY_BROKER_URL"] = broker_url
    os.environ[_DONE_FLAG] = worker
