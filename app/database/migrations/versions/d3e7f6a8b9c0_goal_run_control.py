"""goal run control: planned/paused states, attempt fencing, run config

Revision ID: d3e7f6a8b9c0
Revises: c2d6e5f7a8b9
Create Date: 2026-11-16

Adds the parked ``planned`` (plan awaiting approval) and ``paused``
statuses, ``attempt`` (fencing token: every worker write is conditional on
it), ``pause_requested`` and a ``config`` JSONB (plan-approval flag, critic
model, cost budget).

Operational impact: three ADD COLUMNs with constant defaults/NULL are
metadata-only on PostgreSQL 16; the status CHECK is replaced on a small
table. Existing rows satisfy the new constraint unchanged.

Downgrade: parked runs would violate the old CHECK, so they are marked
``cancelled`` first (they hold no worker and cannot continue without the
dropped columns).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'd3e7f6a8b9c0'
down_revision: Union[str, None] = 'c2d6e5f7a8b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD = "status IN ('queued','running','completed','failed','cancelled')"
_NEW = "status IN ('queued','running','completed','failed','cancelled','planned','paused')"


def upgrade() -> None:
    op.add_column('workflow_runs', sa.Column('config', postgresql.JSONB(), nullable=True))
    op.add_column(
        'workflow_runs', sa.Column('attempt', sa.Integer(), nullable=False, server_default='0')
    )
    op.add_column(
        'workflow_runs',
        sa.Column('pause_requested', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    op.drop_constraint('ck_workflow_runs_status', 'workflow_runs', type_='check')
    op.create_check_constraint('ck_workflow_runs_status', 'workflow_runs', _NEW)


def downgrade() -> None:
    op.execute(
        "UPDATE workflow_runs SET status = 'cancelled', completed_at = now(), "
        "error = 'Cancelled by downgrade' WHERE status IN ('planned','paused')"
    )
    op.drop_constraint('ck_workflow_runs_status', 'workflow_runs', type_='check')
    op.create_check_constraint('ck_workflow_runs_status', 'workflow_runs', _OLD)
    op.drop_column('workflow_runs', 'pause_requested')
    op.drop_column('workflow_runs', 'attempt')
    op.drop_column('workflow_runs', 'config')
