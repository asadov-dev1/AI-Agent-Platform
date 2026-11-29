"""tool_operation_decisions: audited reconciliation of uncertain tool operations

Revision ID: e5f7a9b1c3d4
Revises: d4e6f8a0b2c3
Create Date: 2026-11-29

Adds the decision history behind ``POST /api/v1/tool-operations/{id}/resolve``
and ``/reconcile`` (app/services/tool_operation_service.py):

* ``tool_operation_decisions`` -- one row per decision about an uncertain
  operation: the owner's assertion (``actor = 'owner'``, never ``verified``)
  or the platform's reconciliation against the external system
  (``actor = 'reconciliation'``, ``verified`` when it established the
  outcome). ``outcome`` is ``applied`` | ``not_applied`` | ``unresolved``.
  ``episode`` is the operation's ``tries`` when the decision was made: a
  re-execution after "not applied" starts a new episode.
  - UNIQUE (operation_id, episode) WHERE outcome is final: at most one
    final decision per uncertainty episode -- the database refuses a
    second or conflicting one even if two requests race past the
    application's compare-and-set.
  - UNIQUE (operation_id, request_key) WHERE request_key IS NOT NULL: a
    retried request (same Idempotency-Key) is recognised durably.
  - FKs ON DELETE CASCADE to the operation and the owner.
* ``tool_operations`` gains three NULLable columns: ``arguments_sealed``
  (the call's original arguments and non-secret context, sealed with the
  application key, purpose ``tool-operation-arguments``, so reconciliation
  can run later without storing them in clear), ``uncertain_at`` (when the
  current episode became uncertain) and ``notified_tries`` (the episode the
  owner was last notified about: the notification is claimed once per
  episode with a compare-and-set, so duplicate events notify once).

Locking / operational impact: CREATE TABLE plus brief SHARE ROW EXCLUSIVE
locks on ``tool_operations`` and ``users`` for the new foreign keys.
ADD COLUMN of NULLable columns without defaults is a catalog-only change
(no rewrite, no scan). No index is added to an existing table.

Compatibility: the previous application version neither reads nor writes
the new table or columns, so old and new versions can run against the
upgraded schema.

Downgrade drops the table and the three columns: the decision history,
sealed arguments and notification markers are lost; operations keep their
status and ``resolution``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'e5f7a9b1c3d4'
down_revision: Union[str, None] = 'd4e6f8a0b2c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('tool_operations', sa.Column('arguments_sealed', sa.Text(), nullable=True))
    op.add_column('tool_operations', sa.Column('uncertain_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('tool_operations', sa.Column('notified_tries', sa.Integer(), nullable=True))
    op.create_table(
        'tool_operation_decisions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('operation_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('actor', sa.String(length=16), nullable=False),
        sa.Column('outcome', sa.String(length=16), nullable=False),
        sa.Column('verified', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('episode', sa.Integer(), nullable=False),
        sa.Column('evidence', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column('note', sa.String(length=500), nullable=True),
        sa.Column('request_key', sa.String(length=64), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("actor IN ('owner','reconciliation')", name='ck_tool_operation_decisions_actor'),
        sa.CheckConstraint("outcome IN ('applied','not_applied','unresolved')",
                           name='ck_tool_operation_decisions_outcome'),
        sa.CheckConstraint("NOT verified OR (actor = 'reconciliation' AND outcome <> 'unresolved')",
                           name='ck_tool_operation_decisions_verified'),
        sa.ForeignKeyConstraint(['operation_id'], ['tool_operations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_tool_operation_decisions_operation_id_id', 'tool_operation_decisions',
                    ['operation_id', 'id'])
    op.create_index('ix_tool_operation_decisions_user_id', 'tool_operation_decisions', ['user_id'])
    op.create_index(
        'ux_tool_operation_decisions_final', 'tool_operation_decisions', ['operation_id', 'episode'], unique=True,
        postgresql_where=sa.text("outcome IN ('applied','not_applied')"),
    )
    op.create_index(
        'ux_tool_operation_decisions_request_key', 'tool_operation_decisions', ['operation_id', 'request_key'],
        unique=True, postgresql_where=sa.text('request_key IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index('ux_tool_operation_decisions_request_key', table_name='tool_operation_decisions')
    op.drop_index('ux_tool_operation_decisions_final', table_name='tool_operation_decisions')
    op.drop_index('ix_tool_operation_decisions_user_id', table_name='tool_operation_decisions')
    op.drop_index('ix_tool_operation_decisions_operation_id_id', table_name='tool_operation_decisions')
    op.drop_table('tool_operation_decisions')
    op.drop_column('tool_operations', 'notified_tries')
    op.drop_column('tool_operations', 'uncertain_at')
    op.drop_column('tool_operations', 'arguments_sealed')
