"""Removes the sandbox verification accounts and the data they own.

The Node sandbox runtime was verified end to end against the live stack
with two throwaway accounts. This command deletes exactly those accounts
and nothing else::

    python -m app.maintenance.sandbox_verification_cleanup            # dry run
    python -m app.maintenance.sandbox_verification_cleanup --execute  # delete

Safety model
------------
* The usernames are a hard-coded allow-list. There is no pattern match and
  no way to name any other account, from the CLI or from code.
* Everything happens in ONE transaction. A dry run additionally makes that
  transaction READ ONLY, so PostgreSQL itself rejects any write.
* Before deleting, every parent row in scope is locked FOR UPDATE (users,
  then workspaces, projects, conversations, messages, sandboxes). A foreign
  key insert needs FOR KEY SHARE on its parent, so no other transaction can
  attach new rows to the scope once it is locked.
* The scope must be CLOSED: every row that would be removed -- directly or
  through an ON DELETE CASCADE / SET NULL -- has to belong to a target
  account. One row owned by, or shared with, any other user refuses the
  whole run (for example another user's membership in a target workspace).
* Rows are deleted explicitly, child tables first, and each statement's
  row count must equal the count planned beforehand. Any difference raises
  and the transaction is rolled back.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.database.session import dispose_engine, new_session_context

logger = get_logger(__name__)

# The only accounts this command may ever delete.
SANDBOX_VERIFICATION_USERNAMES: frozenset[str] = frozenset(
    {"nodeverify_a6404073", "nodeverify_9c16fbfb"}
)


class CleanupRefusedError(Exception):
    """The cleanup would touch something it does not provably own."""

    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class CleanupReport:
    executed: bool
    requested_usernames: tuple[str, ...]
    # username -> user id, for the accounts that exist.
    found_users: dict[str, int]
    missing_usernames: tuple[str, ...]
    # table -> rows in scope (dry run) / rows deleted (execute).
    row_counts: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "executed": self.executed,
            "requested_usernames": list(self.requested_usernames),
            "found_users": self.found_users,
            "missing_usernames": list(self.missing_usernames),
            "row_counts": self.row_counts,
            "total_rows": sum(self.row_counts.values()),
        }


# --- Scope --------------------------------------------------------------
# Every fragment is parameterised only by :uids, the ids of the locked
# target users. Each one is the set of rows a user delete reaches through
# the schema's foreign keys.
_UIDS = "CAST(:uids AS integer[])"
_WORKSPACES = f"SELECT id FROM workspaces WHERE owner_id = ANY({_UIDS})"
_PROJECTS = (
    f"SELECT id FROM projects WHERE owner_id = ANY({_UIDS}) "
    f"OR workspace_id IN ({_WORKSPACES})"
)
_CONVERSATIONS = f"SELECT id FROM conversations WHERE user_id = ANY({_UIDS})"
_MESSAGES = f"SELECT id FROM messages WHERE conversation_id IN ({_CONVERSATIONS})"
_SANDBOXES = (
    f"SELECT id FROM sandboxes WHERE user_id = ANY({_UIDS}) "
    f"OR project_id IN ({_PROJECTS})"
)
_EXECUTIONS = (
    f"SELECT id FROM executions WHERE user_id = ANY({_UIDS}) "
    f"OR conversation_id IN ({_CONVERSATIONS})"
)

# Parent rows locked before verification, parents before children.
_LOCKS: tuple[tuple[str, str], ...] = (
    ("workspaces", _WORKSPACES),
    ("projects", _PROJECTS),
    ("conversations", _CONVERSATIONS),
    ("messages", _MESSAGES),
    ("sandboxes", _SANDBOXES),
)

# (description, FROM/WHERE clause matching rows that break ownership).
_OWNERSHIP_VIOLATIONS: tuple[tuple[str, str], ...] = (
    (
        "project in a target workspace is owned by another user",
        f"projects WHERE id IN ({_PROJECTS}) AND owner_id <> ALL({_UIDS})",
    ),
    (
        "target-owned project lives in another user's workspace",
        f"projects WHERE id IN ({_PROJECTS}) AND workspace_id NOT IN ({_WORKSPACES})",
    ),
    (
        "another user is a member of a target workspace",
        f"workspace_members WHERE workspace_id IN ({_WORKSPACES}) "
        f"AND user_id <> ALL({_UIDS})",
    ),
    (
        "target user is a member of another user's workspace",
        f"workspace_members WHERE user_id = ANY({_UIDS}) "
        f"AND workspace_id NOT IN ({_WORKSPACES})",
    ),
    (
        "another user is a member of a target project",
        f"project_members WHERE project_id IN ({_PROJECTS}) "
        f"AND user_id <> ALL({_UIDS})",
    ),
    (
        "target user is a member of another user's project",
        f"project_members WHERE user_id = ANY({_UIDS}) "
        f"AND project_id NOT IN ({_PROJECTS})",
    ),
    (
        "sandbox in a target project belongs to another user",
        f"sandboxes WHERE id IN ({_SANDBOXES}) AND user_id <> ALL({_UIDS})",
    ),
    (
        "target user's sandbox lives in another user's project",
        f"sandboxes WHERE id IN ({_SANDBOXES}) AND project_id NOT IN ({_PROJECTS})",
    ),
    (
        "target sandbox is linked to another user's conversation",
        f"sandboxes WHERE id IN ({_SANDBOXES}) AND conversation_id IS NOT NULL "
        f"AND conversation_id NOT IN ({_CONVERSATIONS})",
    ),
    (
        "another user's sandbox is linked to a target conversation",
        f"sandboxes WHERE conversation_id IN ({_CONVERSATIONS}) "
        f"AND id NOT IN ({_SANDBOXES})",
    ),
    (
        "another user's conversation is attached to a target project",
        f"conversations WHERE project_id IN ({_PROJECTS}) "
        f"AND user_id <> ALL({_UIDS})",
    ),
    (
        "target conversation is attached to another user's project",
        f"conversations WHERE id IN ({_CONVERSATIONS}) AND project_id IS NOT NULL "
        f"AND project_id NOT IN ({_PROJECTS})",
    ),
    (
        "execution owner and conversation owner differ",
        f"executions WHERE id IN ({_EXECUTIONS}) AND (user_id <> ALL({_UIDS}) "
        f"OR conversation_id NOT IN ({_CONVERSATIONS}) OR id NOT IN ({_MESSAGES}))",
    ),
    (
        "usage record owner and conversation/message owner differ",
        f"usage_records WHERE (user_id = ANY({_UIDS}) AND ("
        f"(conversation_id IS NOT NULL AND conversation_id NOT IN ({_CONVERSATIONS})) "
        f"OR (message_id IS NOT NULL AND message_id NOT IN ({_MESSAGES})))) "
        f"OR (user_id <> ALL({_UIDS}) AND (conversation_id IN ({_CONVERSATIONS}) "
        f"OR message_id IN ({_MESSAGES})))",
    ),
)

# (table, WHERE clause), children before parents. `users` is handled last
# and separately because it is additionally pinned to the exact usernames.
_DELETIONS: tuple[tuple[str, str], ...] = (
    ("sandbox_events", f"sandbox_id IN ({_SANDBOXES})"),
    ("outbox", f"sandbox_id IN ({_SANDBOXES}) OR message_id IN ({_MESSAGES})"),
    ("sandboxes", f"id IN ({_SANDBOXES})"),
    ("execution_events", f"execution_id IN ({_EXECUTIONS})"),
    ("execution_metrics", f"message_id IN ({_MESSAGES})"),
    ("task_analyses", f"message_id IN ({_MESSAGES})"),
    (
        "usage_records",
        f"user_id = ANY({_UIDS}) OR conversation_id IN ({_CONVERSATIONS}) "
        f"OR message_id IN ({_MESSAGES})",
    ),
    ("executions", f"id IN ({_EXECUTIONS})"),
    ("messages", f"id IN ({_MESSAGES})"),
    ("conversations", f"id IN ({_CONVERSATIONS})"),
    (
        "project_members",
        f"project_id IN ({_PROJECTS}) OR user_id = ANY({_UIDS})",
    ),
    ("projects", f"id IN ({_PROJECTS})"),
    (
        "workspace_members",
        f"workspace_id IN ({_WORKSPACES}) OR user_id = ANY({_UIDS})",
    ),
    ("workspaces", f"id IN ({_WORKSPACES})"),
    ("refresh_tokens", f"user_id = ANY({_UIDS})"),
)
_USERS_WHERE = f"id = ANY({_UIDS}) AND username = ANY(CAST(:names AS varchar[]))"


def _validate_usernames(usernames) -> tuple[str, ...]:
    requested = tuple(sorted(set(usernames)))
    if not requested:
        raise CleanupRefusedError(["no usernames were given"])
    not_allowed = [name for name in requested if name not in SANDBOX_VERIFICATION_USERNAMES]
    if not_allowed:
        raise CleanupRefusedError(
            [f"{name!r} is not a sandbox verification account" for name in not_allowed]
        )
    return requested


async def _count(session: AsyncSession, from_where: str, params: dict) -> int:
    result = await session.execute(text(f"SELECT count(*) FROM {from_where}"), params)
    return int(result.scalar_one())


async def cleanup_sandbox_verification_users(
    session: AsyncSession,
    *,
    usernames=SANDBOX_VERIFICATION_USERNAMES,
    execute: bool = False,
) -> CleanupReport:
    """Plans (and with ``execute=True`` performs) the cleanup inside the
    session's current transaction.

    Never commits or rolls back: the caller owns the transaction and must
    roll back if this raises. Raises ``CleanupRefusedError`` when a name is
    not allow-listed, when ownership cannot be proven, or when a delete
    removes a different number of rows than planned.
    """
    requested = _validate_usernames(usernames)
    names = list(requested)

    # Lock the accounts first: from here on nothing new can reference them.
    result = await session.execute(
        text(
            "SELECT id, username FROM users "
            "WHERE username = ANY(CAST(:names AS varchar[])) ORDER BY id"
            + (" FOR UPDATE" if execute else "")
        ),
        {"names": names},
    )
    found = {row.username: int(row.id) for row in result}
    unexpected = [name for name in found if name not in requested]
    if unexpected:  # exact-match guard, independent of the SQL comparison
        raise CleanupRefusedError(
            [f"database returned unrequested account {name!r}" for name in unexpected]
        )
    missing = tuple(name for name in requested if name not in found)
    if not found:
        return CleanupReport(execute, requested, {}, missing, {})

    params = {"uids": sorted(found.values())}
    if execute:
        for table, scope in _LOCKS:
            await session.execute(
                text(f"SELECT id FROM {table} WHERE id IN ({scope}) ORDER BY id FOR UPDATE"),
                params,
            )

    violations = []
    for description, from_where in _OWNERSHIP_VIOLATIONS:
        rows = await _count(session, from_where, params)
        if rows:
            violations.append(f"{description} ({rows} row(s))")
    if violations:
        raise CleanupRefusedError(violations)

    user_params = {**params, "names": names}
    planned = {
        table: await _count(session, f"{table} WHERE {where}", params)
        for table, where in _DELETIONS
    }
    planned["users"] = await _count(session, f"users WHERE {_USERS_WHERE}", user_params)
    if planned["users"] != len(found):
        raise CleanupRefusedError(
            [f"expected {len(found)} user row(s) in scope, found {planned['users']}"]
        )
    if not execute:
        return CleanupReport(False, requested, found, missing, planned)

    deleted: dict[str, int] = {}
    statements = [(t, w, params) for t, w in _DELETIONS]
    statements.append(("users", _USERS_WHERE, user_params))
    for table, where, statement_params in statements:
        result = await session.execute(
            text(f"DELETE FROM {table} WHERE {where}"), statement_params
        )
        deleted[table] = result.rowcount
        if deleted[table] != planned[table]:
            raise CleanupRefusedError(
                [
                    f"{table}: planned to delete {planned[table]} row(s) but "
                    f"deleted {deleted[table]}"
                ]
            )

    remaining = await _count(session, f"users WHERE id = ANY({_UIDS})", params)
    if remaining:
        raise CleanupRefusedError([f"{remaining} target user row(s) still present"])
    return CleanupReport(True, requested, found, missing, deleted)


async def run_cleanup(*, usernames=SANDBOX_VERIFICATION_USERNAMES, execute: bool = False) -> CleanupReport:
    """Runs the cleanup in its own transaction: commit only after a fully
    verified ``execute`` run, roll back in every other case."""
    _validate_usernames(usernames)
    async with new_session_context() as session:
        try:
            if not execute:
                await session.execute(text("SET TRANSACTION READ ONLY"))
            report = await cleanup_sandbox_verification_users(
                session, usernames=usernames, execute=execute
            )
            if execute:
                await session.commit()
            else:
                await session.rollback()
        except BaseException:
            await session.rollback()
            raise
    logger.info(
        "sandbox verification cleanup finished",
        extra={"cleanup_report": report.as_dict()},
    )
    return report


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.maintenance.sandbox_verification_cleanup",
        description="Delete the sandbox verification accounts and their data.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="actually delete and commit (default: read-only dry run)",
    )
    parser.add_argument(
        "--username",
        action="append",
        choices=sorted(SANDBOX_VERIFICATION_USERNAMES),
        help="limit the run to this account (repeatable; default: all of them)",
    )
    return parser.parse_args(argv)


async def _main_async(args: argparse.Namespace) -> CleanupReport:
    try:
        return await run_cleanup(
            usernames=args.username or SANDBOX_VERIFICATION_USERNAMES,
            execute=args.execute,
        )
    finally:
        await dispose_engine()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = asyncio.run(_main_async(args))
    except CleanupRefusedError as exc:
        print(json.dumps({"refused": exc.reasons}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(report.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
