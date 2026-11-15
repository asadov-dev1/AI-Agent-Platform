"""add message_update event type to execution_events

Revision ID: e8f9a0b1c2d3
Revises: d4e5f6a7b8c9
Create Date: 2026-11-08
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e8f9a0b1c2d3'
down_revision: Union[str, None] = 'd4e5f6a7b8c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # Replace the CHECK constraint to add 'message_update' alongside all
    # previously allowed event types. Uses a DO block to drop whichever
    # constraint name exists (explicit or auto-generated).
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'execution_events'::regclass
                AND conname = 'ck_execution_events_event_type'
            ) THEN
                ALTER TABLE execution_events DROP CONSTRAINT ck_execution_events_event_type;
            ELSIF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'execution_events'::regclass
                AND conname = 'execution_events_event_type_check'
            ) THEN
                ALTER TABLE execution_events DROP CONSTRAINT execution_events_event_type_check;
            END IF;
        END $$;
    """)
    op.create_check_constraint(
        'ck_execution_events_event_type',
        'execution_events',
        "event_type IN ('execution_queued','execution_started','execution_completed','execution_failed','execution_contribution','tool_completed','tool_failed','message_update')",
    )


def downgrade() -> None:
    op.drop_constraint('ck_execution_events_event_type', 'execution_events')
    op.create_check_constraint(
        'ck_execution_events_event_type',
        'execution_events',
        "event_type IN ('execution_queued','execution_started','execution_completed','execution_failed','execution_contribution','tool_completed','tool_failed')",
    )
