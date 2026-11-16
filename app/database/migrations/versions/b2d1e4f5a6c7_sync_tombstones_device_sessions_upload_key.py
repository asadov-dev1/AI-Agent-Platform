"""sync tombstones, device-bound refresh sessions, idempotent uploads

Revision ID: b2d1e4f5a6c7
Revises: a1c0d1e2f3a4
Create Date: 2026-11-16

Additive only; no existing row is rewritten.
* sync_tombstones + AFTER DELETE triggers on the six synchronised tables
  (and an AFTER UPDATE trigger when a memory stops being 'active'), so
  every deletion path -- ORM, bulk DELETE, FK cascade -- is recorded.
  The trigger skips users that no longer exist (user-delete cascade).
* refresh_tokens.device_id (nullable FK, ON DELETE CASCADE) + index.
* project_files.upload_key + a PARTIAL unique index; small tables, the
  index build takes a brief lock on project_files only.
Downgrade drops the triggers, function, table, index and columns.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b2d1e4f5a6c7'
down_revision: Union[str, None] = 'a1c0d1e2f3a4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, resource label, owner column)
_SYNCED = (
    ('conversations', 'conversations', 'user_id'),
    ('memories', 'memories', 'user_id'),
    ('project_files', 'files', 'user_id'),
    ('workflows', 'workflows', 'owner_id'),
    ('proactive_goals', 'goals', 'owner_id'),
    ('notifications', 'notifications', 'user_id'),
)


def upgrade() -> None:
    op.create_table(
        'sync_tombstones',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('resource', sa.String(length=16), nullable=False),
        sa.Column('resource_id', sa.Integer(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "resource IN ('conversations','memories','files','workflows','goals','notifications')",
            name='ck_sync_tombstones_resource',
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_sync_tombstones_user_deleted', 'sync_tombstones', ['user_id', 'deleted_at'])

    op.execute("""
        CREATE FUNCTION sync_record_tombstone() RETURNS trigger AS $$
        DECLARE owner integer;
        BEGIN
            owner := (to_jsonb(OLD) ->> TG_ARGV[1])::integer;
            -- During a user-delete cascade the owner is already gone.
            IF EXISTS (SELECT 1 FROM users WHERE id = owner) THEN
                -- clock_timestamp(), not now(): now() is the transaction START and
                -- could land before a client cursor taken while it was open.
                INSERT INTO sync_tombstones (user_id, resource, resource_id, deleted_at)
                VALUES (owner, TG_ARGV[0], OLD.id, clock_timestamp());
            END IF;
            RETURN NULL;
        END
        $$ LANGUAGE plpgsql
    """)
    for table, resource, owner_col in _SYNCED:
        op.execute(
            f"CREATE TRIGGER trg_{table}_tombstone AFTER DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION sync_record_tombstone('{resource}', '{owner_col}')"
        )
    # A memory that is superseded/archived disappears from the sync feed.
    op.execute(
        "CREATE TRIGGER trg_memories_inactive_tombstone AFTER UPDATE OF status ON memories "
        "FOR EACH ROW WHEN (OLD.status = 'active' AND NEW.status <> 'active') "
        "EXECUTE FUNCTION sync_record_tombstone('memories', 'user_id')"
    )

    op.add_column('refresh_tokens', sa.Column('device_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_refresh_tokens_device_id', 'refresh_tokens', 'devices', ['device_id'], ['id'], ondelete='CASCADE'
    )
    op.create_index('ix_refresh_tokens_device_id', 'refresh_tokens', ['device_id'])

    op.add_column('project_files', sa.Column('upload_key', sa.String(length=64), nullable=True))
    op.create_index(
        'uq_project_files_user_upload_key', 'project_files', ['user_id', 'upload_key'],
        unique=True, postgresql_where=sa.text('upload_key IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index('uq_project_files_user_upload_key', table_name='project_files')
    op.drop_column('project_files', 'upload_key')
    op.drop_index('ix_refresh_tokens_device_id', table_name='refresh_tokens')
    op.drop_constraint('fk_refresh_tokens_device_id', 'refresh_tokens', type_='foreignkey')
    op.drop_column('refresh_tokens', 'device_id')
    op.execute("DROP TRIGGER trg_memories_inactive_tombstone ON memories")
    for table, _r, _o in _SYNCED:
        op.execute(f"DROP TRIGGER trg_{table}_tombstone ON {table}")
    op.execute("DROP FUNCTION sync_record_tombstone()")
    op.drop_index('ix_sync_tombstones_user_deleted', table_name='sync_tombstones')
    op.drop_table('sync_tombstones')
