"""add execution progress event types and execution history indexes

Revision ID: c5d2a8f1e39b
Revises: a9c1e7d4b2f6
Create Date: 2026-11-15 00:00:00.000000

Supports durable execution history and live progress:

* ``execution_events.event_type`` additionally allows ``agent_selected``
  and ``tool_started`` (the CHECK constraint is replaced by a superset).
* ``ix_executions_user_id_id`` -- "my executions, newest first"
  (GET /api/v1/executions).
* ``ix_executions_conversation_id_id`` -- "this conversation's
  executions, newest first" (history filter, and the poll a live SSE
  stream uses to find the executions it must follow).

Operational notes:

* Additive only on upgrade; no existing row is rewritten or removed.
* Replacing the CHECK constraint takes an ACCESS EXCLUSIVE lock on
  ``execution_events`` and re-validates every existing row (one
  sequential scan). The new value list is a superset of the old one, so
  validation cannot fail. On a very large ``execution_events`` table run
  this in a quiet period.
* Both indexes are built non-concurrently inside the migration
  transaction, which blocks writes to ``executions`` for the duration of
  the build (one row per assistant message, three integer columns --
  short, but not instant on a large table).
* DEPLOY ORDER: apply this migration BEFORE releasing application code
  that emits the new event types. That code inserts ``agent_selected``
  when a message is sent, which the old constraint rejects. The previous
  application version is fully compatible with the new schema (it simply
  never writes the new types and does not need the indexes).
* Downgrade drops the indexes and restores the previous constraint. The
  old constraint cannot hold ``agent_selected`` / ``tool_started`` rows,
  so the downgrade DELETES those progress events (only those two types;
  executions, messages and all other events are untouched). Sequence
  numbers of the remaining events keep their gaps, which readers
  tolerate (they resume with ``sequence > N``).
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c5d2a8f1e39b'
down_revision: Union[str, None] = 'a9c1e7d4b2f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONSTRAINT = 'ck_execution_events_event_type'
_PREVIOUS_TYPES = (
    "'execution_queued','execution_started','execution_completed','execution_failed',"
    "'execution_contribution','tool_completed','tool_failed','message_update'"
)
_NEW_TYPES = (
    "'execution_queued','agent_selected','execution_started','execution_completed',"
    "'execution_failed','execution_contribution','tool_started','tool_completed',"
    "'tool_failed','message_update'"
)


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT, 'execution_events', type_='check')
    op.create_check_constraint(
        _CONSTRAINT, 'execution_events', f"event_type IN ({_NEW_TYPES})"
    )
    op.create_index('ix_executions_user_id_id', 'executions', ['user_id', 'id'])
    op.create_index(
        'ix_executions_conversation_id_id', 'executions', ['conversation_id', 'id']
    )


def downgrade() -> None:
    op.drop_index('ix_executions_conversation_id_id', table_name='executions')
    op.drop_index('ix_executions_user_id_id', table_name='executions')
    op.execute(
        "DELETE FROM execution_events "
        "WHERE event_type IN ('agent_selected','tool_started')"
    )
    op.drop_constraint(_CONSTRAINT, 'execution_events', type_='check')
    op.create_check_constraint(
        _CONSTRAINT, 'execution_events', f"event_type IN ({_PREVIOUS_TYPES})"
    )
