"""add execution lease columns (heartbeat_at, recovery_count)

Revision ID: a9c1e7d4b2f6
Revises: f3e4d5c6b7a8
Create Date: 2026-11-14 00:00:00.000000

Supports stale-execution recovery (app/workers/execution_recovery.py):

* ``heartbeat_at``   -- lease clock, refreshed by the owning worker.
* ``recovery_count`` -- reaper re-queue budget and lease fencing token.
* ``ix_executions_open_heartbeat`` -- partial index over open
  ('pending'/'running') executions, the only rows the reaper scans.

Operational notes:

* Additive only; no existing column or row is rewritten. In PostgreSQL
  11+ ``ADD COLUMN ... NOT NULL DEFAULT <constant>`` is a metadata-only
  change (no table rewrite), and the nullable column needs no default.
* Both statements take a brief ACCESS EXCLUSIVE lock on ``executions``.
* The index is created non-concurrently inside the migration
  transaction. It is partial (open executions only), so it is tiny and
  builds near-instantly regardless of history size, but it does block
  writes to ``executions`` for that moment.
* Compatible with the previous application version: old code neither
  reads nor writes the new columns, and ``recovery_count`` has a server
  default. Existing rows get heartbeat_at = NULL / recovery_count = 0;
  nothing is backfilled.
* Downgrade drops the index and both columns (lease history is lost,
  nothing else).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a9c1e7d4b2f6'
down_revision: Union[str, None] = 'f3e4d5c6b7a8'
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.add_column(
        'executions',
        sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'executions',
        sa.Column('recovery_count', sa.Integer(), nullable=False, server_default='0'),
    )
    op.create_index(
        'ix_executions_open_heartbeat',
        'executions',
        ['status', 'heartbeat_at'],
        postgresql_where=sa.text("status IN ('pending','running')"),
    )


def downgrade() -> None:
    op.drop_index('ix_executions_open_heartbeat', table_name='executions')
    op.drop_column('executions', 'recovery_count')
    op.drop_column('executions', 'heartbeat_at')
