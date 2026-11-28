"""execution events: agent_started (orchestration specialist began)

Revision ID: a7c3e9d1f5b2
Revises: f1a3c5e7b9d2
Create Date: 2026-11-28

Allows the ``agent_started`` event type: written by the chat worker right
before a multi-agent orchestration specialist runs, so clients can show
which agent is working (app/workers/tasks.py, on_agent_started). No
column or data changes.

Locking: same as f1a3c5e7b9d2 -- the CHECK constraint is replaced by a
superset, re-added NOT VALID and then validated (one scan that cannot
fail; writers wait for it under the DROP's ACCESS EXCLUSIVE lock).

Compatibility: the previous application version never writes
agent_started; its SSE stream forwards unknown types and clients ignore
them, so old and new versions can run side by side.

Downgrade deletes agent_started rows (progress markers only; the
contributions themselves are execution_contribution events) and restores
the previous constraint.
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'a7c3e9d1f5b2'
down_revision: Union[str, None] = 'f1a3c5e7b9d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONSTRAINT = 'ck_execution_events_event_type'
_PREVIOUS_EVENT_TYPES = (
    "'execution_queued','agent_selected','execution_started','execution_completed',"
    "'execution_failed','execution_contribution','tool_started','tool_completed',"
    "'tool_failed','message_update','execution_cancelled','approval_requested',"
    "'approval_resolved','memory_recalled','model_fallback','reply_delta'"
)
_NEW_EVENT_TYPES = _PREVIOUS_EVENT_TYPES + ",'agent_started'"


def _replace(types: str) -> None:
    op.drop_constraint(_CONSTRAINT, 'execution_events', type_='check')
    op.execute(
        f"ALTER TABLE execution_events ADD CONSTRAINT {_CONSTRAINT} "
        f"CHECK (event_type IN ({types})) NOT VALID"
    )
    op.execute(f"ALTER TABLE execution_events VALIDATE CONSTRAINT {_CONSTRAINT}")


def upgrade() -> None:
    _replace(_NEW_EVENT_TYPES)


def downgrade() -> None:
    op.execute("DELETE FROM execution_events WHERE event_type = 'agent_started'")
    _replace(_PREVIOUS_EVENT_TYPES)
