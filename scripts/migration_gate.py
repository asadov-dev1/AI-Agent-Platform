#!/usr/bin/env python3
"""Migration safety gate.

Statically screens Alembic migration files for operations that are unsafe on a
live database and fails (exit 1) unless the migration carries an explicit,
reviewed approval marker:

    # migration-safety: approved <reason>

Screened (each is irreversible data loss or a long exclusive lock):
  * drop_table / drop_column / drop_constraint
  * alter_column changing type, or setting NOT NULL
  * add_column NOT NULL without a server_default
  * create_index on an existing table without ``postgresql_concurrently=True``
    -- skipped for tables created in the SAME migration (empty, no readers)
  * raw SQL: DROP / TRUNCATE / DELETE FROM / UPDATE without a WHERE
  * a missing downgrade() body (``pass`` only)  [warning, not a failure]

Usage:
  scripts/migration_gate.py                          # every migration file
  scripts/migration_gate.py --since origin/main      # only files changed vs a git ref
  scripts/migration_gate.py path/to/migration.py ... # explicit files

Exit codes: 0 safe/approved, 1 unapproved risk found, 2 usage error.
"""
import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[1] / "app" / "database" / "migrations" / "versions"
APPROVAL = re.compile(r"#\s*migration-safety:\s*approved[ \t]+\S+", re.IGNORECASE)
RAW_RISK = re.compile(r"\b(drop\s+(table|column|index|schema|constraint)|truncate|delete\s+from)\b", re.IGNORECASE)
UPDATE_NO_WHERE = re.compile(r"\bupdate\s+\w+\s+set\b(?!.*\bwhere\b)", re.IGNORECASE | re.DOTALL)


def _kw(call: ast.Call, name: str):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _const(node):
    return node.value if isinstance(node, ast.Constant) else None


def _op_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "op":
        return f.attr
    return None


def _sql_text(node) -> str:
    if node is None:
        return ""
    return " ".join(str(n.value) for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str))


def screen(path: Path) -> tuple[list[str], list[str]]:
    source = path.read_text()
    tree = ast.parse(source)
    problems, warnings = [], []
    upgrade = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None)
    downgrade = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "downgrade"), None)
    if downgrade is not None and all(isinstance(n, (ast.Pass, ast.Expr)) for n in downgrade.body) and \
            not any(isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) for n in downgrade.body):
        warnings.append("downgrade() is empty (irreversible migration)")
    if upgrade is None:
        return ["no upgrade() function"], warnings
    created = set()
    calls = [n for n in ast.walk(upgrade) if isinstance(n, ast.Call) and _op_name(n)]
    for call in calls:
        if _op_name(call) == "create_table" and call.args and _const(call.args[0]):
            created.add(_const(call.args[0]))
    for call in calls:
        name, line = _op_name(call), call.lineno
        if name in ("drop_table", "drop_column", "drop_constraint"):
            problems.append(f"line {line}: op.{name} destroys data/constraints")
        elif name == "alter_column":
            if _kw(call, "type_") is not None:
                problems.append(f"line {line}: alter_column changes a column type (table rewrite / lock)")
            nullable = _kw(call, "nullable")
            if nullable is not None and _const(nullable) is False:
                problems.append(f"line {line}: alter_column SET NOT NULL scans the table under lock")
        elif name == "add_column" and len(call.args) >= 2:
            column = call.args[1]
            if isinstance(column, ast.Call):
                nullable = _kw(column, "nullable")
                has_default = _kw(column, "server_default") is not None
                if nullable is not None and _const(nullable) is False and not has_default:
                    problems.append(f"line {line}: add_column NOT NULL without server_default fails on existing rows")
        elif name == "create_index":
            table = _const(call.args[1]) if len(call.args) > 1 else None
            if table not in created:
                concurrent = _kw(call, "postgresql_concurrently")
                if _const(concurrent) is not True:
                    problems.append(f"line {line}: create_index on existing table '{table}' without "
                                    "postgresql_concurrently=True (blocks writes while it builds)")
        elif name in ("execute",):
            sql = _sql_text(call)
            if RAW_RISK.search(sql):
                problems.append(f"line {line}: raw SQL with destructive statement")
            elif UPDATE_NO_WHERE.search(sql):
                problems.append(f"line {line}: raw UPDATE without WHERE (full-table rewrite)")
    if problems and APPROVAL.search(source):
        warnings.extend(f"APPROVED: {p}" for p in problems)
        problems = []
    return problems, warnings


def changed_files(ref: str) -> list[Path]:
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AM", f"{ref}...HEAD", "--", str(VERSIONS)],
                         capture_output=True, text=True, check=True).stdout.split()
    return [Path(p) for p in out if p.endswith(".py")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--since", help="only screen migrations added/changed since this git ref")
    args = parser.parse_args()
    if args.since:
        files = changed_files(args.since)
    elif args.files:
        files = args.files
    else:
        files = sorted(VERSIONS.glob("*.py"))
    failed = False
    for path in files:
        problems, warnings = screen(path)
        for w in warnings:
            print(f"WARN  {path.name}: {w}")
        for p in problems:
            print(f"FAIL  {path.name}: {p}")
            failed = True
    print(f"migration gate: {len(files)} file(s) screened, {'UNAPPROVED RISK' if failed else 'ok'}")
    if failed:
        print("Review the operation; if it is intentional and safe for the deployed data, add\n"
              "'# migration-safety: approved <reason>' to the migration and get it reviewed.", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
