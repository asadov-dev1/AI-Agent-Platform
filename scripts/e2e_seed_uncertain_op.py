"""Seed (or remove) one synthetic UNCERTAIN tool operation in the ISOLATED
E2E database, for the Playwright uncertain-operation journey
(frontend/tests/uncertain-operation-resolution.spec.ts).

    python scripts/e2e_seed_uncertain_op.py seed    --owner pw_uop_...   -> prints JSON
    python scripts/e2e_seed_uncertain_op.py cleanup --owner pw_uop_...
    python scripts/e2e_seed_uncertain_op.py audit   --owner pw_uop_... --operation N   (read-only)

Run through scripts/e2e_seed_uncertain_op.sh, which picks the right
environment (host E2E stack, or the disposable image stack of
scripts/e2e_image_stack.sh, where it runs inside the API image so the
application's own key seals the arguments).

This is a CLI against the database, deliberately not an API endpoint: no
seeding route exists in any build. Guards (all must hold, or it exits 2):
  * DATABASE_URL names the ``aiagent_e2e`` database;
  * the owner is an existing account whose username starts with ``pw_``
    (a disposable account the Playwright suite registered itself).

What it writes, all owned by that account and tagged with a fixture marker:
a conversation (title ``e2e-fixture:uncertain-op``) holding one failed
assistant message + execution, and one ``tool_operations`` row in status
``uncertain`` for the synthetic tool ``e2e_synthetic_send`` (not a
registered tool: nothing can execute or reconcile it). The arguments
include a synthetic secret: the row stores them only sealed with the
application key (``seal_arguments``) plus the redacted summary the real
ledger computes. The owner is then notified through the real
``announce_uncertain`` path (preferences, once per episode).

``cleanup`` deletes only marker conversations of that ``pw_`` owner (the
execution, operation and decisions cascade) and that owner's notifications
pointing at those operations. Nothing else is touched.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from urllib.parse import urlparse

MARKER = "e2e-fixture:uncertain-op"
TOOL_ID = "e2e_synthetic_send"
# Synthetic, recognisable secret: the spec asserts it never reaches the page.
SECRET = "sk-e2e-SYNTHETIC-SECRET-do-not-display"


def _guard(owner: str) -> None:
    db = urlparse(os.environ.get("DATABASE_URL", "").replace("+asyncpg", "")).path.lstrip("/")
    if db != "aiagent_e2e":
        sys.stderr.write("refusing: DATABASE_URL is not the aiagent_e2e database\n")
        sys.exit(2)
    if not owner.startswith("pw_") or len(owner) > 64:
        sys.stderr.write("refusing: owner must be a disposable pw_* test account\n")
        sys.exit(2)


async def _owner_id(session, owner: str) -> int:
    from sqlalchemy import text

    row = (await session.execute(text("select id from users where username = :u"), {"u": owner})).first()
    if row is None:
        sys.stderr.write(f"refusing: no account {owner!r}\n")
        sys.exit(2)
    return int(row[0])


async def seed(owner: str) -> dict:
    from app.database.session import new_worker_session_context
    from app.domain.conversations.models import Conversation, Execution, Message
    from app.domain.tool_operations.models import ToolOperation
    from app.tools.base import ToolContext
    from app.tools.idempotency import (
        _summary,
        announce_uncertain,
        arguments_digest,
        seal_arguments,
    )

    arguments = {"recipient": "e2e-recipient@example.invalid", "subject": "E2E synthetic message",
                 "api_token": SECRET}
    async with new_worker_session_context() as session:
        user_id = await _owner_id(session, owner)
        conversation = Conversation(user_id=user_id, title=MARKER)
        session.add(conversation)
        await session.flush()
        message = Message(conversation_id=conversation.id, role="assistant", content="",
                          status="failed", error="E2E fixture: the worker was lost mid-call")
        session.add(message)
        await session.flush()
        now = datetime.now(UTC)
        session.add(Execution(id=message.id, conversation_id=conversation.id, user_id=user_id,
                              status="failed", started_at=now, completed_at=now))
        await session.flush()
        digest = arguments_digest(arguments)
        context = ToolContext(user_id=user_id, conversation_id=conversation.id, execution_id=message.id)
        operation = ToolOperation(
            user_id=user_id, execution_id=message.id, step_key="chat", tool_id=TOOL_ID,
            operation_key=f"e2e-{message.id:010d}-{digest[:40]}"[:64], arguments_digest=digest, ordinal=0,
            status="uncertain", side_effect="external", provider_idempotent=False, attempt=0,
            executor_attempt=0, tries=1, summary=_summary(arguments), reference=None,
            arguments_sealed=seal_arguments(arguments, context),
            error="E2E fixture: the executor was lost while the external call was in flight.",
            started_at=now, uncertain_at=now,
        )
        session.add(operation)
        await session.commit()
        op_id, execution_id = operation.id, message.id
    await announce_uncertain(op_id)
    return {"operation_id": op_id, "execution_id": execution_id, "tool_id": TOOL_ID, "secret": SECRET}


async def cleanup(owner: str) -> dict:
    from sqlalchemy import text

    from app.database.session import new_worker_session_context

    async with new_worker_session_context() as session:
        user_id = await _owner_id(session, owner)
        ops = [r[0] for r in await session.execute(text(
            "select o.id from tool_operations o join executions e on e.id = o.execution_id "
            "join conversations c on c.id = e.conversation_id where c.user_id = :u and c.title = :m"),
            {"u": user_id, "m": MARKER})]
        notes = 0
        if ops:
            notes = (await session.execute(text(
                "delete from notifications where user_id = :u and resource_type = 'tool_operation' "
                "and resource_id = any(:ids)"), {"u": user_id, "ids": ops})).rowcount
        convs = (await session.execute(text(
            "delete from conversations where user_id = :u and title = :m"), {"u": user_id, "m": MARKER})).rowcount
        await session.commit()
    return {"operations": len(ops), "notifications": notes, "conversations": convs}


async def audit(owner: str, operation_id: int) -> dict:
    """Read-only: the audit entries recorded for one of this owner's
    operations (audit logs have no owner-facing endpoint)."""
    from sqlalchemy import text

    from app.database.session import new_worker_session_context

    async with new_worker_session_context() as session:
        user_id = await _owner_id(session, owner)
        rows = (await session.execute(text(
            "select a.action, a.actor_user_id, a.details from audit_logs a join tool_operations o "
            "on a.resource_type = 'tool_operation' and a.resource_id = o.id::text "
            "where o.id = :op and o.user_id = :u order by a.id"), {"op": operation_id, "u": user_id})).all()
    return {"entries": [{"action": r[0], "actor_user_id": r[1], "outcome": (r[2] or {}).get("outcome"),
                         "decision_id": (r[2] or {}).get("decision_id")} for r in rows]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["seed", "cleanup", "audit"])
    parser.add_argument("--owner", required=True)
    parser.add_argument("--operation", type=int)
    args = parser.parse_args()
    _guard(args.owner)
    if args.action == "audit":
        result = asyncio.run(audit(args.owner, args.operation or 0))
    else:
        result = asyncio.run(seed(args.owner) if args.action == "seed" else cleanup(args.owner))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
