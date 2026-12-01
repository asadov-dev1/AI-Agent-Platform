"""project knowledge base: file chunks

Revision ID: c4e6a8b0d2f1
Revises: b2d4f6a8c0e1
Create Date: 2026-12-01

Adds ``project_file_chunks`` (searchable passages of project files, with
an optional pgvector embedding and a full-text vector) and two counters
on ``project_files``. Additive only: the new table is empty, and the two
NOT NULL columns have a constant server default, which PostgreSQL 11+
adds without a table rewrite. Existing files keep working; they have no
chunks until reprocessed. Downgrade drops the table and the counters.
"""
import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "c4e6a8b0d2f1"
down_revision = "b2d4f6a8c0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_files",
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "project_files",
        sa.Column("embedded_chunks", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.create_table(
        "project_file_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "file_id", sa.Integer(),
            sa.ForeignKey("project_files.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "project_id", sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column(
            "search_tsv", postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', content)", persisted=True),
        ),
    )
    op.create_index(
        "ix_project_file_chunks_file_id", "project_file_chunks",
        ["file_id", "chunk_index"], unique=True,
    )
    op.create_index("ix_project_file_chunks_project_id", "project_file_chunks", ["project_id"])
    op.create_index(
        "ix_project_file_chunks_search_tsv", "project_file_chunks", ["search_tsv"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_project_file_chunks_embedding_hnsw", "project_file_chunks", ["embedding"],
        postgresql_using="hnsw", postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_table("project_file_chunks")
    op.drop_column("project_files", "embedded_chunks")
    op.drop_column("project_files", "chunk_count")
