"""Regression tests for the Alembic migration graph and schema coverage.

These tests are intentionally kept outside ``tests/`` so they do not load
the application test conftest (which initializes the configured database
and Redis). They perform static graph/AST checks only and never connect to
a database.
"""
import ast
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

import app.database.models  # noqa: F401  -- populate Base.metadata
from app.database.base import Base


REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "app" / "database" / "migrations"
VERSIONS_DIR = MIGRATIONS_DIR / "versions"

EXPECTED_CHAIN = [
    "3cb700e60365",
    "7e122bca3557",
    "832c372cd152",
    "1fb0ff7f4b27",
    "ea9f6752de2b",
    "cfa7980ea15b",
    "22f4fb538a56",
    "0243361a036e",
    "23050e5a2dcb",
    "87d7b7836dcd",
    "04bbce1cafd7",
    "cb7169dfb163",
    "8a7b3c2d1e5f",
    "b7c41e9a2d63",
    "d4e5f6a7b8c9",
    "e8f9a0b1c2d3",
    "f3e4d5c6b7a8",
    "a9c1e7d4b2f6",
    "c5d2a8f1e39b",
    "d7e1f0a2b3c4",
    "e8f2a1b3c4d5",
    "f9a3b2c4d5e6",
    "a0b4c3d5e6f7",
    "b1c5d4e6f7a8",
    "c2d6e5f7a8b9",
    "d3e7f6a8b9c0",
    "e4f8a7b9c0d1",
    "f5a9c3d7e1b2",
    "a7c1d9e2b4f6",
    "b8d2e4f6a1c3",
    "c9e3f5a7b1d2",
    "d1a4b6c8e0f2",
    "e2b5c7d9f1a3",
    "a1c0d1e2f3a4",
    "b2d1e4f5a6c7",
    "c3e5f7a9b1d2",
    "d4f6a8b0c2e3",
    "e5a7c9b1d3f4",
    "f7c9e1a3b5d6",
    "a8d2f4b6c9e1",
    "b9e2a4c6d8f0",
    "c2a4e6f8b1d3",
    "a16b2c4d6e8f",
    "b17e3a5c7d9f",
    "c18a2e4f6b8d",
    "f1a3c5e7b9d2",
    "a7c3e9d1f5b2",
    "b3d5f7a9c1e4",
    "d4e6f8a0b2c3",
    "e5f7a9b1c3d4",
    "a1c3e5f7b9d2",
    "b2d4f6a8c0e1",
    "c4e6a8b0d2f1",
    "d5f7a9c1e3b2",
    "e7b9d1f3a5c6",
    "f1c3e5a7b9d2",
    "a8c0e2f4b6d8",
    "c6e8a0b2d4f7",
    "d7f9b1c3e5a8",
]
EXPECTED_HEAD = EXPECTED_CHAIN[-1]


def _script_directory() -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return ScriptDirectory.from_config(config)


def _migration_source(revision: str) -> Path:
    matches = list(VERSIONS_DIR.glob(f"{revision}_*.py"))
    assert len(matches) == 1, f"expected exactly one source for {revision}"
    return matches[0]


def _create_table_revisions() -> dict[str, list[str]]:
    """Map each table created by a migration to its revision id(s)."""
    created: dict[str, list[str]] = {}
    for path in sorted(VERSIONS_DIR.glob("*.py")):
        revision = path.name.split("_", 1)[0]
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "create_table" or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                created.setdefault(first.value, []).append(revision)
    return created


def test_single_head_and_expected_linear_chain() -> None:
    script = _script_directory()
    assert script.get_heads() == [EXPECTED_HEAD]
    assert script.get_bases() == ["3cb700e60365"]
    chain = [
        revision.revision
        for revision in reversed(list(script.walk_revisions("base", "heads")))
    ]
    assert chain == EXPECTED_CHAIN


def test_every_orm_table_is_created_by_exactly_one_migration() -> None:
    created = _create_table_revisions()
    orm_tables = set(Base.metadata.tables)
    assert orm_tables <= set(created), (
        f"ORM tables with no create_table migration: {sorted(orm_tables - set(created))}"
    )
    duplicates = {
        table: revisions for table, revisions in created.items() if len(revisions) > 1
    }
    assert duplicates == {}, f"tables created by multiple migrations: {duplicates}"


def test_sandbox_tables_exist_before_outbox_sandbox_reference() -> None:
    created = _create_table_revisions()
    for table in ("sandboxes", "outbox"):
        assert table in created
        assert len(created[table]) == 1
        assert EXPECTED_CHAIN.index(created[table][0]) < EXPECTED_CHAIN.index(
            "8a7b3c2d1e5f"
        )


def test_outbox_revision_converts_constraint_to_partial_index() -> None:
    source = _migration_source("8a7b3c2d1e5f").read_text()
    assert (
        "op.drop_constraint('uq_outbox_message_id_status', 'outbox', type_='unique')"
        in source
    )
    assert "op.drop_index('ix_outbox_message_id_status'" not in source
    assert "op.create_unique_constraint(" in source


def test_sandbox_v2_revision_is_a_compatibility_noop() -> None:
    tree = ast.parse(_migration_source("cb7169dfb163").read_text())
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    for name in ("upgrade", "downgrade"):
        body = functions[name].body
        assert len(body) == 1 and isinstance(body[0], ast.Pass), (
            f"{name}() must stay a no-op; 04bbce1cafd7 owns the sandbox DDL"
        )


def test_outbox_delivery_tracking_revision_adds_attempts_and_error() -> None:
    source = _migration_source("b7c41e9a2d63").read_text()
    tree = ast.parse(source)
    upgrade = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )
    calls = [
        node
        for node in ast.walk(upgrade)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    added_columns = set()
    for call in calls:
        if call.func.attr != "add_column" or len(call.args) < 2:
            continue
        column = call.args[1]
        if (
            isinstance(column, ast.Call)
            and isinstance(column.func, ast.Attribute)
            and column.func.attr == "Column"
            and column.args
            and isinstance(column.args[0], ast.Constant)
        ):
            added_columns.add(column.args[0].value)
    created_indexes = {
        call.args[0].value
        for call in calls
        if call.func.attr == "create_index"
        and call.args
        and isinstance(call.args[0], ast.Constant)
    }
    assert {"attempts", "last_error"} <= added_columns
    assert "ix_outbox_status_created_at" in created_indexes


def _upgrade_calls(revision: str) -> list[ast.Call]:
    tree = ast.parse(_migration_source(revision).read_text())
    upgrade = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )
    return [
        node
        for node in ast.walk(upgrade)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]


def _constant_list(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.List) and all(
        isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts
    ):
        return [e.value for e in node.elts]
    return None


def test_usage_records_revision_has_correct_keys_types_and_uniqueness() -> None:
    """Pins the Phase 1 corrections to f3e4d5c6b7a8: the primary key must
    not be a foreign key to users, ``metadata`` must be JSONB like every
    other payload column, and message_id must be unique."""
    calls = _upgrade_calls("f3e4d5c6b7a8")
    create_table = next(c for c in calls if c.func.attr == "create_table")

    foreign_keys = []
    jsonb_columns = set()
    for arg in create_table.args[1:]:
        if not isinstance(arg, ast.Call) or not isinstance(arg.func, ast.Attribute):
            continue
        if arg.func.attr == "ForeignKeyConstraint" and len(arg.args) >= 2:
            foreign_keys.append((_constant_list(arg.args[0]), _constant_list(arg.args[1])))
        if arg.func.attr == "Column" and arg.args and isinstance(arg.args[0], ast.Constant):
            column_name = arg.args[0].value
            type_source = ast.unparse(arg.args[1]) if len(arg.args) > 1 else ""
            if "JSONB" in type_source:
                jsonb_columns.add(column_name)

    assert (["id"], ["users.id"]) not in foreign_keys, "primary key must not reference users.id"
    assert (["user_id"], ["users.id"]) in foreign_keys
    assert (["conversation_id"], ["conversations.id"]) in foreign_keys
    assert (["message_id"], ["messages.id"]) in foreign_keys
    assert "metadata" in jsonb_columns, "metadata must be JSONB, not JSON"

    unique_indexes = {
        c.args[0].value
        for c in calls
        if c.func.attr == "create_index"
        and c.args
        and isinstance(c.args[0], ast.Constant)
        and any(
            kw.arg == "unique" and isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in c.keywords
        )
    }
    assert "ix_usage_records_message_id" in unique_indexes


def test_usage_records_migration_matches_orm_columns() -> None:
    """Column names in the migration must equal the ORM table's columns, so
    ``alembic check`` cannot report drift for this revision once applied."""
    calls = _upgrade_calls("f3e4d5c6b7a8")
    create_table = next(c for c in calls if c.func.attr == "create_table")
    migration_columns = {
        arg.args[0].value
        for arg in create_table.args[1:]
        if isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Attribute)
        and arg.func.attr == "Column"
        and arg.args
        and isinstance(arg.args[0], ast.Constant)
    }
    orm_columns = set(Base.metadata.tables["usage_records"].columns.keys())
    assert migration_columns == orm_columns


def test_browser_automation_upgrade_tolerates_legacy_sandbox_runtime_check_name():
    """The deployed database's sandboxes table predates the named check
    constraints and carries PostgreSQL's default ``sandboxes_runtime_check``.
    c9e3f5a7b1d2 must not require the canonical name to exist (a plain
    ``drop_constraint("ck_sandboxes_runtime")`` aborted the whole upgrade in
    the 2026-11-21 restore rehearsal)."""
    source = next(VERSIONS_DIR.glob("c9e3f5a7b1d2_*.py")).read_text()
    tree = ast.parse(source)
    upgrade = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade")
    body = ast.get_source_segment(source, upgrade)
    assert 'drop_constraint("ck_sandboxes_runtime"' not in body
    assert "DROP CONSTRAINT IF EXISTS ck_sandboxes_runtime" in body
    assert "DROP CONSTRAINT IF EXISTS sandboxes_runtime_check" in body
    assert 'create_check_constraint("ck_sandboxes_runtime"' in body
