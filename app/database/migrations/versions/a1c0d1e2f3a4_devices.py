"""add devices (cross-platform device registration)

Revision ID: a1c0d1e2f3a4
Revises: e2b5c7d9f1a3
Create Date: 2026-11-16

New table only; no data is touched and downgrade drops it.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a1c0d1e2f3a4'
down_revision: Union[str, None] = 'e2b5c7d9f1a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'devices',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('device_uid', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('platform', sa.String(length=12), nullable=False),
        sa.Column('app_version', sa.String(length=32), nullable=True),
        sa.Column('push_provider', sa.String(length=8), server_default='none', nullable=False),
        sa.Column('push_token', sa.Text(), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("platform IN ('web','android','ios','windows','macos','linux')", name='ck_devices_platform'),
        sa.CheckConstraint("push_provider IN ('none','webpush','fcm','apns')", name='ck_devices_push_provider'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'device_uid', name='uq_devices_user_uid'),
    )
    op.create_index('ix_devices_user_id', 'devices', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_devices_user_id', table_name='devices')
    op.drop_table('devices')
