"""Real-PostgreSQL round trip of revision d4e6f8a0b2c3 (tool_operations).

Uses a THROWAWAY database next to the test database, like
test_execution_event_archive_migration.py; skipped unless DATABASE_URL
names ``aiagent_test``. Checks the table, the unique operation key, the
one-scope and status constraints, cascade on run deletion, the partial
index predicate, a clean downgrade and re-upgrade.
"""
import pytest

from migration_tests.test_execution_event_archive_migration import _alembic, _sql, pytestmark, scratch_db  # noqa: F401,F811

REVISION, PREVIOUS = "d4e6f8a0b2c3", "b3d5f7a9c1e4"


def _seed(db: str) -> None:
    _sql(
        db,
        "INSERT INTO users (id, username, password_hash, is_active) VALUES (1, 'mig_user', 'x', true)",
        "INSERT INTO workflow_runs (id, user_id, trigger, definition, status, input) "
        "VALUES (1, 1, 'goal', '{}'::jsonb, 'running', '')",
    )


def _insert(key: str, *, run="1", execution="NULL", status="executing") -> str:
    return (
        "INSERT INTO tool_operations (user_id, workflow_run_id, execution_id, step_key, tool_id, operation_key, "
        f"arguments_digest, ordinal, status, side_effect, attempt) VALUES (1, {run}, {execution}, 's1', 't', "
        f"'{key}', 'd', 0, '{status}', 'external', 0)"
    )


def test_upgrade_constraints_downgrade_and_reupgrade(scratch_db):
    import asyncpg

    _alembic(scratch_db, "upgrade", PREVIOUS)
    _seed(scratch_db)
    _alembic(scratch_db, "upgrade", REVISION)

    _sql(scratch_db, _insert("k1"))
    with pytest.raises(asyncpg.UniqueViolationError):
        _sql(scratch_db, _insert("k1"))
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(scratch_db, _insert("k2", run="NULL"))  # no scope
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(scratch_db, _insert("k3", status="done"))

    (index,) = _sql(
        scratch_db,
        "SELECT pg_get_indexdef(i.indexrelid) AS d, i.indisvalid AS v FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'ix_tool_operations_user_id_uncertain'",
    )
    assert index[0]["v"] and "status)::text = 'uncertain'" in index[0]["d"]

    _sql(scratch_db, "DELETE FROM workflow_runs WHERE id = 1")
    (left,) = _sql(scratch_db, "SELECT count(*) AS n FROM tool_operations")
    assert left[0]["n"] == 0  # cascades with its run

    _alembic(scratch_db, "downgrade", PREVIOUS)
    (exists,) = _sql(scratch_db, "SELECT to_regclass('tool_operations') AS t")
    assert exists[0]["t"] is None
    _alembic(scratch_db, "upgrade", REVISION)
    (exists,) = _sql(scratch_db, "SELECT to_regclass('tool_operations') AS t")
    assert exists[0]["t"] is not None
