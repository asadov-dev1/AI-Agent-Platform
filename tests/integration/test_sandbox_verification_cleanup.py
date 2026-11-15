"""Tests for app.maintenance.sandbox_verification_cleanup against real
PostgreSQL: the two allow-listed accounts and everything they own are
removed, and nothing belonging to anyone else is ever touched."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.database.session import get_session_factory
from app.domain.conversations.models import (
    Conversation,
    Execution,
    ExecutionEvent,
    Message,
    Outbox,
)
from app.domain.sandbox.models import Sandbox, SandboxEvent
from app.domain.usages.models import UsageRecord
from app.domain.users.models import User
from app.domain.users.refresh_token_model import RefreshToken
from app.domain.workspaces.models import (
    Project,
    ProjectMember,
    Workspace,
    WorkspaceMember,
)
from app.maintenance import sandbox_verification_cleanup as cleanup_module
from app.maintenance.sandbox_verification_cleanup import (
    SANDBOX_VERIFICATION_USERNAMES,
    CleanupRefusedError,
    cleanup_sandbox_verification_users,
    main,
    run_cleanup,
)

TARGET_A = "nodeverify_a6404073"
TARGET_B = "nodeverify_9c16fbfb"
BYSTANDER = "cleanup_bystander"

_ALL_TABLES = (
    "users", "refresh_tokens", "workspaces", "workspace_members", "projects",
    "project_members", "sandboxes", "sandbox_events", "outbox", "conversations",
    "messages", "executions", "execution_events", "usage_records",
)
# Rows one _seed_account() call creates, per table.
_FOOTPRINT = {
    "users": 1, "refresh_tokens": 1, "workspaces": 1, "workspace_members": 1,
    "projects": 1, "project_members": 1, "sandboxes": 1, "sandbox_events": 1,
    "outbox": 2, "conversations": 1, "messages": 2, "executions": 1,
    "execution_events": 1, "usage_records": 1,
}
# What the report says for one account: the footprint plus the tables the
# cleanup covers that the seed leaves empty.
_REPORTED = {**_FOOTPRINT, "execution_metrics": 0, "task_analyses": 0}


async def _seed_account(session, username: str) -> dict:
    """One account owning a row in every user-reachable table."""
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            token_family_id=str(uuid.uuid4()),
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
    )
    workspace = Workspace(owner_id=user.id, name=f"{username} ws")
    session.add(workspace)
    await session.flush()
    project = Project(workspace_id=workspace.id, owner_id=user.id, name=f"{username} proj")
    session.add_all(
        [project, WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")]
    )
    await session.flush()
    conversation = Conversation(user_id=user.id, project_id=project.id, title="t")
    session.add_all(
        [conversation, ProjectMember(project_id=project.id, user_id=user.id, role="owner")]
    )
    await session.flush()
    sandbox = Sandbox(
        project_id=project.id,
        user_id=user.id,
        conversation_id=conversation.id,
        runtime="node",
        command="node main.js",
        status="completed",
    )
    question = Message(conversation_id=conversation.id, role="user", content="q")
    answer = Message(conversation_id=conversation.id, role="assistant", content="a")
    session.add_all([sandbox, question, answer])
    await session.flush()
    session.add(
        Execution(
            id=answer.id, conversation_id=conversation.id, user_id=user.id, status="completed"
        )
    )
    await session.flush()
    session.add_all(
        [
            SandboxEvent(sandbox_id=sandbox.id, sequence=1, event_type="sandbox_queued"),
            Outbox(sandbox_id=sandbox.id, task_type="run_sandbox", status="delivered"),
            Outbox(message_id=answer.id, task_type="generate_reply", status="delivered"),
            ExecutionEvent(execution_id=answer.id, sequence=1, event_type="execution_queued"),
            UsageRecord(
                user_id=user.id,
                conversation_id=conversation.id,
                message_id=answer.id,
                model_id="test/model",
            ),
        ]
    )
    await session.flush()
    return {
        "user": user, "workspace": workspace, "project": project,
        "conversation": conversation, "sandbox": sandbox,
    }


async def _table_counts(session) -> dict[str, int]:
    counts = {}
    for table in _ALL_TABLES:
        counts[table] = (
            await session.execute(text(f"SELECT count(*) FROM {table}"))
        ).scalar_one()
    return counts


async def _usernames(session) -> set[str]:
    return set((await session.execute(select(User.username))).scalars())


async def test_deletes_only_the_verification_accounts_and_their_data(db_session):
    await _seed_account(db_session, BYSTANDER)
    bystander_counts = await _table_counts(db_session)
    assert bystander_counts == _FOOTPRINT
    await _seed_account(db_session, TARGET_A)
    await _seed_account(db_session, TARGET_B)

    report = await cleanup_sandbox_verification_users(db_session, execute=True)

    assert report.executed is True
    assert set(report.found_users) == {TARGET_A, TARGET_B}
    assert report.missing_usernames == ()
    assert report.row_counts == {table: 2 * rows for table, rows in _REPORTED.items()}
    # Exactly the bystander's rows are left, in every table.
    assert await _table_counts(db_session) == bystander_counts
    assert await _usernames(db_session) == {BYSTANDER}


async def test_dry_run_reports_the_plan_and_deletes_nothing(db_session):
    await _seed_account(db_session, BYSTANDER)
    await _seed_account(db_session, TARGET_A)
    before = await _table_counts(db_session)

    report = await cleanup_sandbox_verification_users(db_session)

    assert report.executed is False
    assert report.found_users.keys() == {TARGET_A}
    assert report.missing_usernames == (TARGET_B,)
    assert report.row_counts == _REPORTED
    assert await _table_counts(db_session) == before


async def test_absent_accounts_are_a_no_op(db_session):
    await _seed_account(db_session, BYSTANDER)
    before = await _table_counts(db_session)

    report = await cleanup_sandbox_verification_users(db_session, execute=True)

    assert report.found_users == {}
    assert set(report.missing_usernames) == SANDBOX_VERIFICATION_USERNAMES
    assert report.row_counts == {}
    assert await _table_counts(db_session) == before


@pytest.mark.parametrize(
    "usernames",
    [
        [BYSTANDER],
        [TARGET_A, BYSTANDER],
        ["nodeverify_00000000"],  # same shape, not allow-listed
        ["NODEVERIFY_A6404073"],
        ["nodeverify_%"],
        [],
    ],
)
async def test_refuses_any_username_outside_the_allow_list(db_session, usernames):
    await _seed_account(db_session, BYSTANDER)
    await _seed_account(db_session, TARGET_A)
    before = await _table_counts(db_session)

    with pytest.raises(CleanupRefusedError):
        await cleanup_sandbox_verification_users(
            db_session, usernames=usernames, execute=True
        )

    assert await _table_counts(db_session) == before


async def test_similarly_named_accounts_are_left_alone(db_session):
    for name in ("nodeverify_a6404073x", "xnodeverify_a6404073", "nodeverify_deadbeef"):
        db_session.add(User(username=name, password_hash="x"))
    await _seed_account(db_session, TARGET_A)

    await cleanup_sandbox_verification_users(db_session, execute=True)

    assert await _usernames(db_session) == {
        "nodeverify_a6404073x", "xnodeverify_a6404073", "nodeverify_deadbeef",
    }


async def _foreign_workspace_member(session, target, other):
    session.add(
        WorkspaceMember(workspace_id=target["workspace"].id, user_id=other["user"].id)
    )


async def _foreign_project_member(session, target, other):
    session.add(ProjectMember(project_id=target["project"].id, user_id=other["user"].id))


async def _foreign_project_in_target_workspace(session, target, other):
    session.add(
        Project(workspace_id=target["workspace"].id, owner_id=other["user"].id, name="p")
    )


async def _foreign_sandbox_in_target_project(session, target, other):
    session.add(
        Sandbox(
            project_id=target["project"].id, user_id=other["user"].id,
            runtime="node", command="node main.js",
        )
    )


async def _foreign_conversation_in_target_project(session, target, other):
    other["conversation"].project_id = target["project"].id


async def _target_member_of_foreign_workspace(session, target, other):
    session.add(
        WorkspaceMember(workspace_id=other["workspace"].id, user_id=target["user"].id)
    )


async def _target_project_in_foreign_workspace(session, target, other):
    session.add(
        Project(workspace_id=other["workspace"].id, owner_id=target["user"].id, name="p")
    )


async def _target_sandbox_in_foreign_project(session, target, other):
    session.add(
        Sandbox(
            project_id=other["project"].id, user_id=target["user"].id,
            runtime="node", command="node main.js",
        )
    )


async def _foreign_sandbox_linked_to_target_conversation(session, target, other):
    other["sandbox"].conversation_id = target["conversation"].id


@pytest.mark.parametrize(
    "entangle",
    [
        _foreign_workspace_member,
        _foreign_project_member,
        _foreign_project_in_target_workspace,
        _foreign_sandbox_in_target_project,
        _foreign_conversation_in_target_project,
        _target_member_of_foreign_workspace,
        _target_project_in_foreign_workspace,
        _target_sandbox_in_foreign_project,
        _foreign_sandbox_linked_to_target_conversation,
    ],
)
@pytest.mark.parametrize("execute", [False, True])
async def test_refuses_when_another_users_data_is_entangled(db_session, entangle, execute):
    other = await _seed_account(db_session, BYSTANDER)
    target = await _seed_account(db_session, TARGET_A)
    await entangle(db_session, target, other)
    await db_session.flush()
    before = await _table_counts(db_session)

    with pytest.raises(CleanupRefusedError) as exc_info:
        await cleanup_sandbox_verification_users(db_session, execute=execute)

    assert exc_info.value.reasons
    # Refused before the first DELETE: every row is still there.
    assert await _table_counts(db_session) == before
    assert await _usernames(db_session) == {BYSTANDER, TARGET_A}


async def test_refuses_when_a_delete_removes_an_unplanned_row_count(
    db_session, monkeypatch
):
    """The planned-vs-deleted comparison is the last line of defence; force
    a mismatch by widening one DELETE after the plan was computed."""
    await _seed_account(db_session, BYSTANDER)
    await _seed_account(db_session, TARGET_A)
    widened = tuple(
        (table, "TRUE" if table == "refresh_tokens" else where)
        for table, where in cleanup_module._DELETIONS
    )
    real_count = cleanup_module._count

    async def count_with_original_scope(session, from_where, params):
        if from_where == "refresh_tokens WHERE TRUE":
            from_where = "refresh_tokens WHERE user_id = ANY(CAST(:uids AS integer[]))"
        return await real_count(session, from_where, params)

    monkeypatch.setattr(cleanup_module, "_DELETIONS", widened)
    monkeypatch.setattr(cleanup_module, "_count", count_with_original_scope)

    with pytest.raises(CleanupRefusedError, match="refresh_tokens: planned to delete 1"):
        await cleanup_sandbox_verification_users(db_session, execute=True)


async def _committed_usernames() -> set[str]:
    async with get_session_factory()() as session:
        return await _usernames(session)


async def test_run_cleanup_commits_an_execute_run(independent_session):
    await _seed_account(independent_session, BYSTANDER)
    await _seed_account(independent_session, TARGET_A)
    await _seed_account(independent_session, TARGET_B)
    await independent_session.commit()

    report = await run_cleanup(execute=True)

    assert report.executed is True
    assert report.row_counts["users"] == 2
    assert await _committed_usernames() == {BYSTANDER}
    async with get_session_factory()() as session:
        assert await _table_counts(session) == _FOOTPRINT


async def test_run_cleanup_dry_run_is_read_only(independent_session, monkeypatch):
    await _seed_account(independent_session, TARGET_A)
    await independent_session.commit()

    report = await run_cleanup()

    assert report.executed is False
    assert report.row_counts == _REPORTED
    assert await _committed_usernames() == {TARGET_A}

    # Even if a dry run were made to issue DELETEs, the READ ONLY
    # transaction makes PostgreSQL reject them.
    real = cleanup_module.cleanup_sandbox_verification_users

    async def forced_execute(session, *, usernames, execute):
        return await real(session, usernames=usernames, execute=True)

    monkeypatch.setattr(cleanup_module, "cleanup_sandbox_verification_users", forced_execute)
    with pytest.raises(DBAPIError, match="read-only transaction"):
        await run_cleanup()
    assert await _committed_usernames() == {TARGET_A}


async def test_run_cleanup_rolls_back_everything_on_refusal(independent_session):
    other = await _seed_account(independent_session, BYSTANDER)
    target = await _seed_account(independent_session, TARGET_A)
    await _seed_account(independent_session, TARGET_B)
    await _foreign_project_member(independent_session, target, other)
    await independent_session.commit()

    with pytest.raises(CleanupRefusedError):
        await run_cleanup(execute=True)

    # All-or-nothing: the clean account is not deleted either.
    assert await _committed_usernames() == {BYSTANDER, TARGET_A, TARGET_B}


def test_cli_rejects_a_username_outside_the_allow_list(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--execute", "--username", BYSTANDER])
    assert exc_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_cli_defaults_to_a_dry_run_and_prints_the_report(capsys, monkeypatch):
    calls = []

    async def fake_run_cleanup(*, usernames, execute):
        calls.append((frozenset(usernames), execute))
        return cleanup_module.CleanupReport(execute, tuple(sorted(usernames)), {}, (), {})

    async def no_dispose():
        return None

    monkeypatch.setattr(cleanup_module, "run_cleanup", fake_run_cleanup)
    monkeypatch.setattr(cleanup_module, "dispose_engine", no_dispose)

    assert main([]) == 0
    assert main(["--execute", "--username", TARGET_A]) == 0

    assert calls == [
        (SANDBOX_VERIFICATION_USERNAMES, False),
        (frozenset({TARGET_A}), True),
    ]
    first_report = json.loads(capsys.readouterr().out.split("}\n{")[0] + "}")
    assert first_report["executed"] is False
