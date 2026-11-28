"""execution events: reply_delta (streamed reply text)

Revision ID: f1a3c5e7b9d2
Revises: c18a2e4f6b8d
Create Date: 2026-11-28

Allows the ``reply_delta`` event type: fragments of an assistant reply
persisted while the provider streams it (app/workers/execution_progress.py,
ReplyStreamRecorder). No column or data changes.

Locking: the CHECK constraint is replaced by a superset. It is re-added
NOT VALID (catalog-only) and then validated; VALIDATE scans
execution_events once, but every existing row already satisfies the
narrower old constraint, so it cannot fail. The ACCESS EXCLUSIVE lock
taken by DROP CONSTRAINT is held until the migration commits, so writers
to execution_events wait for that scan; on a large table run this in a
quiet window.

Compatibility: the previous application version never writes or reads
reply_delta (its SSE stream forwards unknown event types to clients that
ignore them), so old and new versions can run side by side.

Downgrade deletes reply_delta rows (transient streaming fragments; the
final reply is stored on the message and in message_update) and restores
the previous constraint.
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'f1a3c5e7b9d2'
down_revision: Union[str, None] = 'c18a2e4f6b8d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONSTRAINT = 'ck_execution_events_event_type'
_PREVIOUS_EVENT_TYPES = (
    "'execution_queued','agent_selected','execution_started','execution_completed',"
    "'execution_failed','execution_contribution','tool_started','tool_completed',"
    "'tool_failed','message_update','execution_cancelled','approval_requested',"
    "'approval_resolved','memory_recalled','model_fallback'"
)
_NEW_EVENT_TYPES = _PREVIOUS_EVENT_TYPES + ",'reply_delta'"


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
    op.execute("DELETE FROM execution_events WHERE event_type = 'reply_delta'")
    _replace(_PREVIOUS_EVENT_TYPES)
