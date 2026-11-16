"""add long-term memory (pgvector)

Revision ID: f9a3b2c4d5e6
Revises: e8f2a1b3c4d5
Create Date: 2026-11-15

Requires the ``vector`` extension to be AVAILABLE on the server (the
platform's PostgreSQL image is postgres:16-alpine + pgvector, see
deploy/postgres/Dockerfile). ``CREATE EXTENSION`` needs a role allowed to
create extensions in this database; the Compose-managed role is.

``memories.embedding`` is ``vector(1536)`` with an HNSW cosine index, and
``content_tsv`` is a STORED generated tsvector with a GIN index, so the
same table serves semantic and full-text retrieval.

Downgrade drops the table but deliberately leaves the extension
installed: another database object may have started using it, and an
installed-but-unused extension is harmless.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from pgvector.sqlalchemy import Vector


# revision identifiers, used by Alembic.
revision: str = 'f9a3b2c4d5e6'
down_revision: Union[str, None] = 'e8f2a1b3c4d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')
    op.create_table('memories',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('embedding', Vector(1536), nullable=True),
    sa.Column('embedding_model', sa.String(length=128), nullable=True),
    sa.Column('content_tsv', postgresql.TSVECTOR(), sa.Computed("to_tsvector('simple', content)", persisted=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_accessed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind IN ('fact','preference','note','summary')", name='ck_memories_kind'),
    sa.CheckConstraint("source IN ('user','agent')", name='ck_memories_source'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_memories_content_tsv', 'memories', ['content_tsv'], unique=False, postgresql_using='gin')
    op.create_index('ix_memories_embedding_hnsw', 'memories', ['embedding'], unique=False, postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
    op.create_index('ix_memories_project_id', 'memories', ['project_id'], unique=False)
    op.create_index('ix_memories_user_id_content_hash', 'memories', ['user_id', 'content_hash'], unique=False)
    op.create_index('ix_memories_user_id_id', 'memories', ['user_id', 'id'], unique=False)


def downgrade() -> None:
    op.drop_table('memories')
