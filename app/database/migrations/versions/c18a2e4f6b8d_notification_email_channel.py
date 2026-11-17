"""notification preferences: email channel

Revision ID: c18a2e4f6b8d
Revises: b17e3a5c7d9f
Create Date: 2026-11-17

Adds the email delivery channel to ``notification_preferences`` (Phase 18).
Purely additive: eight columns, each nullable or with a constant server
default, so on PostgreSQL 16 every ADD COLUMN is a catalog-only change (no
table rewrite, brief ACCESS EXCLUSIVE lock only). Existing rows default to
email disabled, so behaviour is unchanged until a user opts in and verifies
an address. The previous application version never reads these columns.
Downgrade drops them (stored addresses are discarded).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c18a2e4f6b8d'
down_revision: Union[str, None] = 'b17e3a5c7d9f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_T = 'notification_preferences'


def upgrade() -> None:
    op.add_column(_T, sa.Column('email_enabled', sa.Boolean(), nullable=False, server_default=sa.text('false')))
    op.add_column(_T, sa.Column('email_min_severity', sa.String(10), nullable=False, server_default='warning'))
    op.add_column(_T, sa.Column('email_address', sa.String(254), nullable=True))
    op.add_column(_T, sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(_T, sa.Column('email_code_hash', sa.String(64), nullable=True))
    op.add_column(_T, sa.Column('email_code_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(_T, sa.Column('email_code_sent_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(_T, sa.Column('email_code_attempts', sa.Integer(), nullable=False, server_default=sa.text('0')))


def downgrade() -> None:
    for col in ('email_code_attempts', 'email_code_sent_at', 'email_code_expires_at', 'email_code_hash',
                'email_verified_at', 'email_address', 'email_min_severity', 'email_enabled'):
        op.drop_column(_T, col)
