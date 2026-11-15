"""add execution_contribution event type to execution_events

Revision ID: d4e5f6a7b8c9
Revises: b7c41e9a2d63
Create Date: 2026-11-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4e5f6a7b8c9'
down_revision: Union[str, None] = 'b7c41e9a2d63'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # The original constraint may be named ck_execution_events_event_type
    # (explicit name) or execution_events_event_type_check (auto-generated
    # by PostgreSQL when no name was specified). Drop whichever exists.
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
        "event_type IN ('execution_queued','execution_started','execution_completed','execution_failed','execution_contribution','tool_completed','tool_failed')",
    )


def downgrade() -> None:
    op.drop_constraint('ck_execution_events_event_type', 'execution_events')
    op.create_check_constraint(
        'ck_execution_events_event_type',
        'execution_events',
        "event_type IN ('execution_queued','execution_started','execution_completed','execution_failed')",
    )
