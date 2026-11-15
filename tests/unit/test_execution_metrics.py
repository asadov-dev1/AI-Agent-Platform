import pytest

from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_metrics_repository import ExecutionMetricsRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.domain.conversations.models import MessageRole, MessageStatus

pytestmark = pytest.mark.asyncio


async def _make_message(db_session, conversation_id):
    return await MessageRepository(db_session).add(
        conversation_id, MessageRole.assistant.value, "x", MessageStatus.completed.value
    )


async def test_get_summary_computes_real_aggregates(db_session):
    user = await UserRepository(db_session).create("metrics_user", "hash")
    conversation = await ConversationRepository(db_session).create(user.id)
    await db_session.commit()

    metrics = ExecutionMetricsRepository(db_session)

    m1 = await _make_message(db_session, conversation.id)
    m2 = await _make_message(db_session, conversation.id)
    m3 = await _make_message(db_session, conversation.id)
    await db_session.commit()

    await metrics.record(m1.id, "completed", latency_ms=100, retry_count=0, model="model-a", agent_id="coder_agent")
    await metrics.record(m2.id, "completed", latency_ms=300, retry_count=1, model="model-a", agent_id="general_agent")
    await metrics.record(m3.id, "failed", latency_ms=200, retry_count=3, model="model-b", agent_id="coder_agent")
    await db_session.commit()

    summary = await metrics.get_summary()

    assert summary["total_count"] == 3
    assert summary["completed_count"] == 2
    assert summary["failed_count"] == 1
    assert summary["success_rate"] == pytest.approx(2 / 3)
    assert summary["avg_latency_ms"] == pytest.approx(200.0)
    assert summary["avg_retry_count"] == pytest.approx(4 / 3)
    assert summary["by_model"] == {"model-a": 2, "model-b": 1}
    assert summary["by_agent"] == {"coder_agent": 2, "general_agent": 1}


async def test_get_summary_with_no_data_returns_none_rates_not_errors(db_session):
    metrics = ExecutionMetricsRepository(db_session)
    summary = await metrics.get_summary()

    assert summary["total_count"] == 0
    assert summary["success_rate"] is None
    assert summary["avg_latency_ms"] is None


async def test_record_is_idempotent_per_message(db_session):
    """Upsert-on-conflict: recording twice for the same message_id
    must not raise or create a duplicate row."""
    user = await UserRepository(db_session).create("metrics_idempotent_user", "hash")
    conversation = await ConversationRepository(db_session).create(user.id)
    await db_session.commit()

    metrics = ExecutionMetricsRepository(db_session)
    message = await _make_message(db_session, conversation.id)
    await db_session.commit()

    await metrics.record(message.id, "completed", latency_ms=50, retry_count=0, model="m", agent_id="a")
    await metrics.record(message.id, "completed", latency_ms=999, retry_count=9, model="m", agent_id="a")
    await db_session.commit()

    summary = await metrics.get_summary()
    assert summary["total_count"] == 1
