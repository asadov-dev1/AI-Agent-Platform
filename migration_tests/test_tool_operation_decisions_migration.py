"""Real-PostgreSQL round trip of revision e5f7a9b1c3d4
(tool_operation_decisions + three tool_operations columns).

Uses a THROWAWAY database next to the test database (skipped unless
DATABASE_URL names ``aiagent_test``). Checks that existing operations are
preserved, the new columns are NULLable with no rewrite of existing rows,
the one-final-decision-per-episode and request-key indexes, the
actor/outcome/verified constraints, cascades, a clean downgrade that keeps
the operations, and re-upgrade.
"""
import pytest

from migration_tests.test_execution_event_archive_migration import _alembic, _sql, pytestmark, scratch_db  # noqa: F401,F811

REVISION, PREVIOUS = "e5f7a9b1c3d4", "d4e6f8a0b2c3"


def _seed(db: str) -> None:
    _sql(
        db,
        "INSERT INTO users (id, username, password_hash, is_active) VALUES (1, 'mig_user', 'x', true)",
        "INSERT INTO workflow_runs (id, user_id, trigger, definition, status, input) "
        "VALUES (1, 1, 'goal', '{}'::jsonb, 'running', '')",
        "INSERT INTO tool_operations (id, user_id, workflow_run_id, step_key, tool_id, operation_key, "
        "arguments_digest, ordinal, status, side_effect, attempt, tries, error) VALUES "
        "(1, 1, 1, 's1', 't', 'k1', 'd', 0, 'uncertain', 'external', 0, 1, 'interrupted')",
    )


def _decision(outcome: str, *, episode=1, actor="owner", verified="false", key="NULL") -> str:
    return ("INSERT INTO tool_operation_decisions (operation_id, user_id, actor, outcome, verified, episode, "
            f"request_key) VALUES (1, 1, '{actor}', '{outcome}', {verified}, {episode}, {key})")


def test_upgrade_constraints_downgrade_and_reupgrade(scratch_db):
    import asyncpg

    _alembic(scratch_db, "upgrade", PREVIOUS)
    _seed(scratch_db)
    _alembic(scratch_db, "upgrade", REVISION)

    (row,) = _sql(scratch_db, "SELECT status, error, arguments_sealed, uncertain_at, notified_tries "
                              "FROM tool_operations WHERE id = 1")
    assert dict(row[0]) == {"status": "uncertain", "error": "interrupted", "arguments_sealed": None,
                            "uncertain_at": None, "notified_tries": None}

    _sql(scratch_db, _decision("unresolved"), _decision("unresolved"), _decision("applied"))
    with pytest.raises(asyncpg.UniqueViolationError):
        _sql(scratch_db, _decision("not_applied"))  # second final decision, same episode
    _sql(scratch_db, _decision("not_applied", episode=2))  # a new episode may be decided
    _sql(scratch_db, _decision("unresolved", episode=3, key="'req-1'"))
    with pytest.raises(asyncpg.UniqueViolationError):
        _sql(scratch_db, _decision("unresolved", episode=3, key="'req-1'"))
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(scratch_db, _decision("applied", episode=9, verified="true"))  # an owner never "verifies"
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(scratch_db, _decision("unresolved", episode=9, actor="reconciliation", verified="true"))
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(scratch_db, _decision("maybe", episode=9))
    _sql(scratch_db, _decision("applied", episode=4, actor="reconciliation", verified="true"))

    (index,) = _sql(
        scratch_db,
        "SELECT pg_get_indexdef(i.indexrelid) AS d, i.indisvalid AS v FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'ux_tool_operation_decisions_final'",
    )
    assert index[0]["v"] and "UNIQUE" in index[0]["d"] and "applied" in index[0]["d"]

    _alembic(scratch_db, "downgrade", PREVIOUS)
    (exists,) = _sql(scratch_db, "SELECT to_regclass('tool_operation_decisions') AS t")
    assert exists[0]["t"] is None
    (kept,) = _sql(scratch_db, "SELECT status FROM tool_operations WHERE id = 1")
    assert kept[0]["status"] == "uncertain"  # operations survive the downgrade
    _alembic(scratch_db, "upgrade", REVISION)
    _sql(scratch_db, _decision("applied"))
    _sql(scratch_db, "DELETE FROM tool_operations WHERE id = 1")
    (left,) = _sql(scratch_db, "SELECT count(*) AS n FROM tool_operation_decisions")
    assert left[0]["n"] == 0  # cascades with its operation
