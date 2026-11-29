"""Phase 15: the migration safety gate flags risky DDL and honours explicit approval."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("migration_gate", Path(__file__).resolve().parents[2] / "scripts" / "migration_gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

HEAD = "from alembic import op\nimport sqlalchemy as sa\n"


def _screen(tmp_path, body, down="    op.drop_table('x')\n", extra=""):
    path = tmp_path / "m.py"
    path.write_text(f"{extra}{HEAD}\ndef upgrade():\n{body}\n\ndef downgrade():\n{down}\n")
    return gate.screen(path)


@pytest.mark.parametrize("body,needle", [
    ("    op.drop_table('users')", "destroys"),
    ("    op.drop_column('users', 'email')", "destroys"),
    ("    op.alter_column('users', 'age', type_=sa.String())", "column type"),
    ("    op.alter_column('users', 'age', nullable=False)", "NOT NULL"),
    ("    op.add_column('users', sa.Column('n', sa.Integer(), nullable=False))", "without server_default"),
    ("    op.create_index('ix_u', 'users', ['a'])", "postgresql_concurrently"),
    ("    op.execute('TRUNCATE users')", "destructive"),
    ("    op.execute('UPDATE users SET a = 1')", "without WHERE"),
])
def test_risky_operations_are_flagged(tmp_path, body, needle):
    problems, _ = _screen(tmp_path, body)
    assert any(needle in p for p in problems), problems


@pytest.mark.parametrize("body", [
    "    op.add_column('users', sa.Column('n', sa.Integer(), nullable=True))",
    "    op.add_column('users', sa.Column('n', sa.Integer(), nullable=False, server_default='0'))",
    "    op.create_index('ix_u', 'users', ['a'], postgresql_concurrently=True)",
    "    op.create_table('fresh', sa.Column('id', sa.Integer()))\n    op.create_index('ix_f', 'fresh', ['id'])",
    "    op.execute(\"UPDATE users SET a = 1 WHERE a IS NULL\")",
])
def test_safe_operations_pass(tmp_path, body):
    problems, _ = _screen(tmp_path, body)
    assert problems == []


def test_explicit_approval_marker_downgrades_to_warning(tmp_path):
    problems, warnings = _screen(tmp_path, "    op.drop_column('users', 'legacy')", extra="# migration-safety: approved column unused since v3, backed up\n")
    assert problems == [] and any(w.startswith("APPROVED") for w in warnings)
    unapproved, _ = _screen(tmp_path, "    op.drop_column('users', 'legacy')", extra="# migration-safety: approved\n")
    assert unapproved  # a marker without a reason does not count


def test_current_head_migration_is_clean():
    head = sorted(gate.VERSIONS.glob("c2a4e6f8b1d3*.py"))
    assert head and gate.screen(head[0])[0] == []


def test_event_retention_migration_is_clean():
    head = sorted(gate.VERSIONS.glob("b3d5f7a9c1e4*.py"))
    assert head and gate.screen(head[0])[0] == []


def test_tool_operations_migration_is_clean():
    head = sorted(gate.VERSIONS.glob("d4e6f8a0b2c3*.py"))
    assert head and gate.screen(head[0])[0] == []


def test_tool_operation_decisions_migration_is_clean():
    head = sorted(gate.VERSIONS.glob("e5f7a9b1c3d4*.py"))
    assert head and gate.screen(head[0])[0] == []
