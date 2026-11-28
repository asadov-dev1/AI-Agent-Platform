"""Real-PostgreSQL round trip of revision b3d5f7a9c1e4 (event retention).

Runs the whole Alembic chain into a THROWAWAY database created next to the
test database (``aiagent_migtest_<random>``), so neither ``aiagent_test``
nor any live database is migrated. Skipped unless DATABASE_URL points at a
database named ``aiagent_test`` (the isolated test setup and CI).

Checks: upgrade creates the table, columns, constraints and partial
indexes (valid, with the intended predicates); existing event rows are
untouched; downgrade moves archived rows back into execution_events with
ids, sequences and timestamps intact and removes the new objects; the
upgrade re-applies cleanly afterwards.
"""
import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
URL = os.environ.get("DATABASE_URL", "")
REVISION, PREVIOUS = "b3d5f7a9c1e4", "a7c3e9d1f5b2"

pytestmark = pytest.mark.skipif(
    not URL.rsplit("?", 1)[0].endswith("/aiagent_test"),
    reason="needs DATABASE_URL pointing at the isolated aiagent_test database",
)


def _url(db: str) -> str:
    return URL.rsplit("/", 1)[0] + "/" + db


def _plain(db: str) -> str:
    return _url(db).replace("postgresql+asyncpg://", "postgresql://")


def _alembic(db: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": _url(db)}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=REPO, env=env,
        capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def _sql(db: str, *statements: str):
    import asyncpg

    async def run():
        conn = await asyncpg.connect(_plain(db))
        try:
            out = []
            for statement in statements:
                out.append(await conn.fetch(statement))
            return out
        finally:
            await conn.close()

    return asyncio.run(run())


@pytest.fixture()
def scratch_db():
    name = f"aiagent_migtest_{uuid.uuid4().hex[:10]}"
    _sql("aiagent_test", f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        _sql("aiagent_test", f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _seed(db: str) -> None:
    _sql(
        db,
        "INSERT INTO users (id, username, password_hash, is_active) VALUES (1, 'mig_user', 'x', true)",
        "INSERT INTO conversations (id, user_id) VALUES (1, 1)",
        "INSERT INTO messages (id, conversation_id, role, content, status) VALUES "
        "(10, 1, 'assistant', 'old', 'completed'), (11, 1, 'assistant', 'new', 'completed')",
        "INSERT INTO executions (id, conversation_id, user_id, status, completed_at) VALUES "
        "(10, 1, 1, 'completed', now() - interval '60 days'), (11, 1, 1, 'running', NULL)",
        "INSERT INTO execution_events (event_id, execution_id, sequence, event_type, payload, created_at) VALUES "
        "(100, 10, 1, 'execution_queued', '{}', '2026-01-01T00:00:00Z'),"
        "(101, 10, 2, 'execution_completed', '{\"a\": 1}', '2026-01-01T00:00:05Z'),"
        "(102, 11, 1, 'execution_queued', '{}', now())",
    )


def test_upgrade_downgrade_round_trip_preserves_events(scratch_db):
    db = scratch_db
    _alembic(db, "upgrade", PREVIOUS)
    _seed(db)
    before = _sql(db, "SELECT event_id, execution_id, sequence, event_type, payload, created_at "
                      "FROM execution_events ORDER BY event_id")[0]

    _alembic(db, "upgrade", REVISION)

    (cols, indexes, constraints, unchanged) = _sql(
        db,
        "SELECT column_name, is_nullable, data_type FROM information_schema.columns "
        "WHERE table_name = 'execution_events_archive' ORDER BY ordinal_position",
        "SELECT i.relname, x.indisvalid, pg_get_expr(x.indpred, x.indrelid) AS pred "
        "FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid "
        "WHERE i.relname IN ('ix_executions_events_compaction_due','ix_executions_events_archive_due') "
        "ORDER BY i.relname",
        "SELECT conname, contype, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'execution_events_archive'::regclass ORDER BY conname",
        "SELECT event_id, execution_id, sequence, event_type, payload, created_at "
        "FROM execution_events ORDER BY event_id",
    )
    assert [(c["column_name"], c["is_nullable"]) for c in cols] == [
        ("event_id", "NO"), ("execution_id", "NO"), ("sequence", "NO"), ("event_type", "NO"),
        ("payload", "NO"), ("created_at", "NO"), ("archived_at", "NO"),
    ]
    assert [c["data_type"] for c in cols if c["column_name"] == "payload"] == ["jsonb"]
    assert [i["relname"] for i in indexes] == ["ix_executions_events_archive_due", "ix_executions_events_compaction_due"]
    assert all(i["indisvalid"] for i in indexes)
    assert "events_archived_at IS NULL" in indexes[0]["pred"] and "cancelled" in indexes[0]["pred"]
    assert "events_compacted_at IS NULL" in indexes[1]["pred"]
    defs = {c["conname"]: c["def"] for c in constraints}
    assert "ON DELETE CASCADE" in defs["fk_execution_events_archive_execution"]
    assert defs["uq_execution_events_archive_execution_id_sequence"] == "UNIQUE (execution_id, sequence)"
    assert defs["execution_events_archive_pkey"] == "PRIMARY KEY (event_id)"
    assert unchanged == before  # existing rows are not moved or rewritten
    markers = _sql(db, "SELECT events_compacted_at, events_archived_at FROM executions")[0]
    assert all(m["events_compacted_at"] is None and m["events_archived_at"] is None for m in markers)

    # Archive execution 10 the way the retention task does, then downgrade.
    _sql(
        db,
        "WITH moved AS (DELETE FROM execution_events WHERE execution_id = 10 RETURNING "
        "event_id, execution_id, sequence, event_type, payload, created_at) "
        "INSERT INTO execution_events_archive (event_id, execution_id, sequence, event_type, payload, created_at) "
        "SELECT * FROM moved",
        "UPDATE executions SET events_archived_at = now() WHERE id = 10",
    )
    _alembic(db, "downgrade", PREVIOUS)

    after, gone = _sql(
        db,
        "SELECT event_id, execution_id, sequence, event_type, payload, created_at "
        "FROM execution_events ORDER BY event_id",
        "SELECT to_regclass('execution_events_archive') AS t, "
        "(SELECT count(*) FROM information_schema.columns WHERE table_name = 'executions' "
        " AND column_name LIKE 'events_%_at') AS cols, "
        "(SELECT count(*) FROM pg_class WHERE relname LIKE 'ix_executions_events_%_due') AS idx",
    )
    assert after == before  # archived history restored verbatim
    assert (gone[0]["t"], gone[0]["cols"], gone[0]["idx"]) == (None, 0, 0)

    _alembic(db, "upgrade", "head")
    assert _sql(db, "SELECT count(*) AS n FROM execution_events_archive")[0][0]["n"] == 0
