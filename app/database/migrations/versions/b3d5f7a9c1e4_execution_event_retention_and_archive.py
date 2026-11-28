"""execution events: retention markers and the archive table

Revision ID: b3d5f7a9c1e4
Revises: a7c3e9d1f5b2
Create Date: 2026-11-28

Adds what app/services/execution_event_retention.py needs:

* ``execution_events_archive`` -- same columns as ``execution_events``
  plus ``archived_at``; FK to executions ON DELETE CASCADE (conversation /
  user deletion still removes archived history); UNIQUE
  (execution_id, sequence), which is also the index every read uses.
* ``executions.events_compacted_at`` / ``events_archived_at`` (nullable,
  no default): which terminal executions were already processed.
* two partial indexes on executions.completed_at covering only terminal
  executions not yet compacted / archived -- the retention work queues.

Locking / operational impact:
* CREATE TABLE and the two nullable ADD COLUMNs are metadata-only; each
  takes a brief ACCESS EXCLUSIVE lock on its table (lock_timeout applies,
  see env.py).
* The indexes are built CONCURRENTLY in an autocommit block (no write
  lock on executions). Right after upgrade they cover every terminal
  execution (none is processed yet), so build time is one scan of
  executions; they shrink as the retention task works through history.
  A failed concurrent build leaves an INVALID index: drop it and re-run.
* No data is moved or rewritten by the migration; existing events stay
  in execution_events until the retention task (a Celery Beat entry)
  processes them.

Compatibility: the previous application version neither reads nor writes
the new columns/table. While no execution is archived, old and new
versions see identical event logs. Once the new version archives
something, an OLD version would no longer see those (30+ day old) events,
so roll back with ``alembic downgrade`` (which restores them), not by
running the old image against an upgraded database for long.

Downgrade moves every archived row back into execution_events
(event_id/sequence preserved, ON CONFLICT DO NOTHING), then drops the
indexes, columns and table. Compacted reply_delta rows are not restored:
they were deleted by policy, and the reply text they carried is on the
message row.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'b3d5f7a9c1e4'
down_revision: Union[str, None] = 'a7c3e9d1f5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TERMINAL = "status IN ('completed','failed','cancelled')"


def upgrade() -> None:
    op.create_table(
        'execution_events_archive',
        sa.Column('event_id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('execution_id', sa.Integer(), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('event_type', sa.String(length=32), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            'archived_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['execution_id'], ['executions.id'], ondelete='CASCADE',
            name='fk_execution_events_archive_execution',
        ),
        sa.PrimaryKeyConstraint('event_id'),
        sa.UniqueConstraint(
            'execution_id', 'sequence',
            name='uq_execution_events_archive_execution_id_sequence',
        ),
    )
    op.add_column('executions', sa.Column('events_compacted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('executions', sa.Column('events_archived_at', sa.DateTime(timezone=True), nullable=True))

    with op.get_context().autocommit_block():
        op.create_index(
            'ix_executions_events_compaction_due',
            'executions',
            ['completed_at'],
            postgresql_where=sa.text(f"{_TERMINAL} AND events_compacted_at IS NULL"),
            postgresql_concurrently=True,
        )
        op.create_index(
            'ix_executions_events_archive_due',
            'executions',
            ['completed_at'],
            postgresql_where=sa.text(f"{_TERMINAL} AND events_archived_at IS NULL"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    # Restore archived history first, so the downgrade loses no event.
    op.execute(
        "INSERT INTO execution_events "
        "(event_id, execution_id, sequence, event_type, payload, created_at) "
        "SELECT event_id, execution_id, sequence, event_type, payload, created_at "
        "FROM execution_events_archive ON CONFLICT DO NOTHING"
    )
    with op.get_context().autocommit_block():
        op.drop_index(
            'ix_executions_events_archive_due', table_name='executions',
            postgresql_concurrently=True,
        )
        op.drop_index(
            'ix_executions_events_compaction_due', table_name='executions',
            postgresql_concurrently=True,
        )
    op.drop_column('executions', 'events_archived_at')
    op.drop_column('executions', 'events_compacted_at')
    op.drop_table('execution_events_archive')
