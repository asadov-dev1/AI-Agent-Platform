"""research lab: sessions, sources, claims

Revision ID: e4f8a7b9c0d1
Revises: d3e7f6a8b9c0
Create Date: 2026-11-16

Adds ``research_sessions`` (question, subquestions, lineage, cited report;
execution is a goal run referenced by ``run_id``), ``research_sources``
(deduplicated per research by canonical-URL hash, with provenance) and
``research_claims`` (verified-or-not statements), with GIN full-text
indexes over generated tsvector columns for the searchable evidence library.

Operational impact: three new empty tables; no existing table is touched,
so nothing is rewritten or locked. Older application versions ignore them.

Downgrade: drops the three tables -- saved research reports and source
libraries are lost (they exist nowhere else), so take a backup first.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'e4f8a7b9c0d1'
down_revision: Union[str, None] = 'd3e7f6a8b9c0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SOURCE_FTS = "to_tsvector('simple', coalesce(title,'') || ' ' || coalesce(snippet,'') || ' ' || coalesce(content,''))"
_CLAIM_FTS = "to_tsvector('simple', claim_text)"


def upgrade() -> None:
    op.create_table(
        'research_sessions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='SET NULL'), nullable=True),
        sa.Column('parent_id', sa.Integer(), sa.ForeignKey('research_sessions.id', ondelete='SET NULL'), nullable=True),
        sa.Column('run_id', sa.Integer(), sa.ForeignKey('workflow_runs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('depth', sa.String(16), nullable=False),
        sa.Column('subquestions', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('report_status', sa.String(16), nullable=False),
        sa.Column('report', postgresql.JSONB(), nullable=True),
        sa.Column('report_markdown', sa.Text(), nullable=True),
        sa.Column('report_error', sa.Text(), nullable=True),
        sa.Column('report_generated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("report_status IN ('pending','ready','failed')", name='ck_research_report_status'),
    )
    op.create_index('ix_research_sessions_owner_id_id', 'research_sessions', ['owner_id', 'id'])
    op.create_index('ix_research_sessions_run_id', 'research_sessions', ['run_id'])
    op.create_index('ix_research_sessions_parent_id', 'research_sessions', ['parent_id'])

    op.create_table(
        'research_sources',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('research_id', sa.Integer(), sa.ForeignKey('research_sessions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('url', sa.String(2000), nullable=False),
        sa.Column('canonical_url', sa.String(2000), nullable=False),
        sa.Column('url_hash', sa.String(64), nullable=False),
        sa.Column('domain', sa.String(255), nullable=False),
        sa.Column('title', sa.String(500), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('snippet', sa.Text(), nullable=False),
        sa.Column('content', sa.Text(), nullable=True),
        sa.Column('content_hash', sa.String(64), nullable=True),
        sa.Column('fetched', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('carried_from_id', sa.Integer(), nullable=True),
        sa.Column('provenance', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('retrieved_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('search_tsv', postgresql.TSVECTOR(), sa.Computed(_SOURCE_FTS, persisted=True), nullable=False),
        sa.UniqueConstraint('research_id', 'url_hash', name='uq_research_sources_research_url'),
    )
    op.create_index('ix_research_sources_owner_id_id', 'research_sources', ['owner_id', 'id'])
    op.create_index('ix_research_sources_domain', 'research_sources', ['owner_id', 'domain'])
    op.create_index('ix_research_sources_search_tsv', 'research_sources', ['search_tsv'], postgresql_using='gin')

    op.create_table(
        'research_claims',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('research_id', sa.Integer(), sa.ForeignKey('research_sessions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('claim_text', sa.Text(), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('time_sensitive', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('section', sa.String(200), nullable=False),
        sa.Column('supporting', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('contradicting', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('independent_domains', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('challenge', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('search_tsv', postgresql.TSVECTOR(), sa.Computed(_CLAIM_FTS, persisted=True), nullable=False),
        sa.CheckConstraint("kind IN ('fact','estimate')", name='ck_research_claims_kind'),
        sa.CheckConstraint(
            "status IN ('verified','single_source','contradicted','outdated','unsupported')",
            name='ck_research_claims_status',
        ),
    )
    op.create_index('ix_research_claims_research_id', 'research_claims', ['research_id'])
    op.create_index('ix_research_claims_owner_id_id', 'research_claims', ['owner_id', 'id'])
    op.create_index('ix_research_claims_search_tsv', 'research_claims', ['search_tsv'], postgresql_using='gin')


def downgrade() -> None:
    op.drop_table('research_claims')
    op.drop_table('research_sources')
    op.drop_table('research_sessions')
