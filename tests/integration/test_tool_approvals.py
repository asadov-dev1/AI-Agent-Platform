"""Human-in-the-loop approvals: the worker-side gate and the API."""
import asyncio

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.domain.approvals.models import ToolApproval
from app.domain.conversations.models import ExecutionEvent
from app.repositories.approval_repository import ApprovalRepository
from app.tools.http_fetch_tool import HttpFetchTool
from app.workers.approval_gate import ExecutionApprovalGate
from app.workers.execution_progress import ExecutionProgress
from tests.execution_fixtures import create_conversation, create_pending_execution, create_user
from tests.platform_helpers import register_and_login, user_id_of


@pytest.fixture
def fast_polling(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "approval_poll_interval_seconds", 0.05)
    monkeypatch.setattr(settings, "approval_timeout_seconds", 5.0)
    return settings


async def _execution(session, username):
    """Returns (user id, execution id) as plain ints: the helpers below
    expire the session, and an expired ORM attribute cannot be loaded
    lazily under asyncio."""
    user = await create_user(session, username)
    user_id = user.id
    conversation_id = await create_conversation(session, user)
    return user_id, await create_pending_execution(session, user, conversation_id)


async def _wait_for_pending(session, execution_id) -> tuple[int, str, str]:
    """(approval id, status, risk level) of the execution's approval."""
    for _ in range(100):
        row = (
            await session.execute(
                select(ToolApproval.id, ToolApproval.status, ToolApproval.risk_level).where(
                    ToolApproval.execution_id == execution_id
                )
            )
        ).one_or_none()
        await session.rollback()
        if row is not None:
            return tuple(row)
        await asyncio.sleep(0.02)
    raise AssertionError("the gate never created an approval request")


async def _events(session, execution_id) -> list[tuple[str, dict]]:
    session.expire_all()
    rows = (
        await session.execute(
            select(ExecutionEvent)
            .where(ExecutionEvent.execution_id == execution_id)
            .order_by(ExecutionEvent.sequence)
        )
    ).scalars().all()
    return [(r.event_type, r.payload) for r in rows]


@pytest.mark.parametrize("decision, expected", [("approved", True), ("rejected", False)])
async def test_gate_waits_for_the_owners_decision(
    independent_session, fast_polling, decision, expected
):
    session = independent_session
    user_id, execution_id = await _execution(session, f"gate_{decision}")
    from app.database.session import new_worker_session_context

    async with new_worker_session_context() as worker_session:
        gate = ExecutionApprovalGate(
            ExecutionProgress(worker_session, execution_id), execution_id, user_id
        )
        waiting = asyncio.create_task(
            gate(HttpFetchTool(), {"url": "https://example.com/", "api_key": "sk-secret-123456"})
        )
        approval_id, status, risk_level = await _wait_for_pending(session, execution_id)
        assert status == "pending" and risk_level == "high"
        assert not waiting.done()  # genuinely blocked on the human

        assert await ApprovalRepository(session).decide(approval_id, user_id, decision, "because")
        await session.commit()
        approved, reason = await asyncio.wait_for(waiting, timeout=5)

    assert approved is expected
    events = await _events(session, execution_id)
    types = [t for t, _ in events]
    assert types[-2:] == ["approval_requested", "approval_resolved"]
    assert events[-1][1]["status"] == decision
    # Event payloads go through the sanitizer: a credential-shaped
    # argument is never shown in the progress stream.
    assert "sk-secret-123456" not in str(events[-2][1])


async def test_unanswered_request_expires_and_is_treated_as_not_approved(
    independent_session, fast_polling, monkeypatch
):
    monkeypatch.setattr(fast_polling, "approval_timeout_seconds", 0.2)
    session = independent_session
    user_id, execution_id = await _execution(session, "gate_expiry")
    from app.database.session import new_worker_session_context

    async with new_worker_session_context() as worker_session:
        gate = ExecutionApprovalGate(
            ExecutionProgress(worker_session, execution_id), execution_id, user_id
        )
        approved, reason = await asyncio.wait_for(
            gate(HttpFetchTool(), {"url": "https://example.com/"}), timeout=5
        )
    assert approved is False and reason == "no answer in time"
    approval_id, status, _ = await _wait_for_pending(session, execution_id)
    assert status == "expired"
    # Too late to approve now.
    assert not await ApprovalRepository(session).decide(approval_id, user_id, "approved", None)


async def test_approval_api_is_owner_only_and_decides_exactly_once(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    owner = await register_and_login(client, "approval_owner")
    stranger = await register_and_login(client, "approval_stranger")
    owner_id = await user_id_of(client, owner)

    from app.domain.users.models import User
    from datetime import datetime, timedelta, timezone

    user = await session.get(User, owner_id)
    conversation_id = await create_conversation(session, user)
    execution_id = await create_pending_execution(session, user, conversation_id)
    approval = await ApprovalRepository(session).add(
        execution_id=execution_id, user_id=owner_id, tool_id="http_fetch", risk_level="high",
        arguments={"url": "https://example.com/", "password": "hunter2"}, status="pending",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
    )
    await session.commit()

    listed = await client.get("/api/v1/approvals?status=pending", headers=owner)
    assert [a["id"] for a in listed.json()] == [approval.id]
    assert "hunter2" not in listed.text  # arguments are sanitized on the way out
    assert (await client.get("/api/v1/approvals", headers=stranger)).json() == []

    # Someone else's approval is a 404 -- never decidable, never confirmed to exist.
    assert (
        await client.post(f"/api/v1/approvals/{approval.id}/approve", headers=stranger)
    ).status_code == 404
    assert (await client.post(f"/api/v1/approvals/{approval.id}/approve")).status_code in (401, 403)

    approved = await client.post(
        f"/api/v1/approvals/{approval.id}/approve", json={"reason": "ok"}, headers=owner
    )
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    # A decision is final.
    assert (
        await client.post(f"/api/v1/approvals/{approval.id}/reject", headers=owner)
    ).status_code == 409
    assert (
        await client.post(f"/api/v1/approvals/{approval.id}/approve", headers=owner)
    ).status_code == 409
    assert (await client.post("/api/v1/approvals/999999/approve", headers=owner)).status_code == 404


async def test_expired_approval_cannot_be_approved_through_the_api(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    owner = await register_and_login(client, "approval_late")
    owner_id = await user_id_of(client, owner)
    from app.domain.users.models import User
    from datetime import datetime, timedelta, timezone

    user = await session.get(User, owner_id)
    execution_id = await create_pending_execution(
        session, user, await create_conversation(session, user)
    )
    approval = await ApprovalRepository(session).add(
        execution_id=execution_id, user_id=owner_id, tool_id="http_fetch", risk_level="high",
        arguments={}, status="pending",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    await session.commit()
    response = await client.post(f"/api/v1/approvals/{approval.id}/approve", headers=owner)
    assert response.status_code == 409


async def _set_running(session, execution_id) -> None:
    from sqlalchemy import text

    await session.execute(
        text("UPDATE executions SET status = 'running', recovery_count = 0 WHERE id = :id"),
        {"id": execution_id},
    )
    await session.commit()


async def test_cancel_during_the_wait_stops_the_attempt_without_events(
    independent_session, fast_polling
):
    """Regression: the cancel endpoint expires the pending approval, and
    the gate used to report that as "no answer in time" -- appending
    ``approval_resolved`` (and, from the agent, ``tool_failed``) after
    ``execution_cancelled`` and running another model round for a stopped
    run. With the claim's fencing token the wait ends in
    ExecutionLeaseLost and writes nothing."""
    from sqlalchemy import text

    from app.database.session import new_worker_session_context
    from app.workers.execution_recovery import ExecutionLeaseLost

    session = independent_session
    user_id, execution_id = await _execution(session, "gate_cancel")
    await _set_running(session, execution_id)

    async with new_worker_session_context() as worker_session:
        gate = ExecutionApprovalGate(
            ExecutionProgress(worker_session, execution_id), execution_id, user_id, recovery_count=0
        )
        waiting = asyncio.create_task(gate(HttpFetchTool(), {"url": "https://example.com/"}))
        _, status, _ = await _wait_for_pending(session, execution_id)
        assert status == "pending"
        # What the cancel endpoint commits: the execution and its approvals.
        await session.execute(
            text("UPDATE executions SET status = 'cancelled' WHERE id = :id"), {"id": execution_id}
        )
        assert await ApprovalRepository(session).expire_for_execution(execution_id) == 1
        await session.commit()
        with pytest.raises(ExecutionLeaseLost):
            await asyncio.wait_for(waiting, timeout=5)

    types = [t for t, _ in await _events(session, execution_id)]
    assert types[-1] == "approval_requested" and "approval_resolved" not in types


async def test_owned_execution_still_resolves_with_the_fence(independent_session, fast_polling):
    """The fence only stops attempts that lost their execution: a running,
    owned execution gets the owner's decision exactly as before."""
    from app.database.session import new_worker_session_context

    session = independent_session
    user_id, execution_id = await _execution(session, "gate_owned")
    await _set_running(session, execution_id)

    async with new_worker_session_context() as worker_session:
        gate = ExecutionApprovalGate(
            ExecutionProgress(worker_session, execution_id), execution_id, user_id, recovery_count=0
        )
        waiting = asyncio.create_task(gate(HttpFetchTool(), {"url": "https://example.com/"}))
        approval_id, _, _ = await _wait_for_pending(session, execution_id)
        assert await ApprovalRepository(session).decide(approval_id, user_id, "approved", None)
        await session.commit()
        assert await asyncio.wait_for(waiting, timeout=5) == (True, "approved")

    types = [t for t, _ in await _events(session, execution_id)]
    assert types[-2:] == ["approval_requested", "approval_resolved"]
