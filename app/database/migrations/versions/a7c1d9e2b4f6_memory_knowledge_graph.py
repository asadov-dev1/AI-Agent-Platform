"""memory v2 and knowledge graph

Revision ID: a7c1d9e2b4f6
Revises: f5a9c3d7e1b2
Create Date: 2026-11-16

Extends ``memories`` (scope, tier, status, certainty, confidence, version,
expiry, supersession, workspace/agent targets) and adds ``memory_versions``,
``memory_sources``, ``memory_conflicts``, ``memory_settings`` and the graph
tables ``kg_entities``, ``kg_relations``, ``kg_evidence`` and
``memory_entity_links``.

Operational impact: the new ``memories`` columns have constant defaults, so
PostgreSQL 16 adds them without rewriting the table; the one UPDATE
(backfilling scope/certainty for existing rows) touches only rows that
differ from the defaults. The kind CHECK is dropped and re-created (brief
ACCESS EXCLUSIVE lock; validated against existing rows). All other changes
are new, empty tables. Older application versions keep working: they
ignore the new columns, and every pre-existing kind value stays valid.

Backfill: a memory with a project becomes scope 'project'; agent-written
memories become certainty 'inferred' (they were never user-confirmed);
user-written ones stay 'stated'.

Downgrade: drops the new tables and columns. Version history, provenance,
conflicts and the whole knowledge graph are lost, and memories of the new
kinds ('decision', 'episode') are converted to 'note' so the old CHECK
holds. Take a backup first.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a7c1d9e2b4f6'
down_revision: Union[str, None] = 'f5a9c3d7e1b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = "'fact','preference','note','summary','decision','episode'"
SOURCE_TYPES = "'manual','conversation','message','goal_run','research','code_project','file','agent'"
ENTITY_TYPES = ("'person','organization','project','concept','document','decision',"
                "'repository','technology','event','other'")
CERT = "'stated','inferred','uncertain'"


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=None if nullable else sa.text('now()'), nullable=nullable)


def upgrade() -> None:
    op.add_column('memories', sa.Column('workspace_id', sa.Integer(), nullable=True))
    op.add_column('memories', sa.Column('agent_id', sa.String(64), nullable=True))
    op.add_column('memories', sa.Column('scope', sa.String(16), server_default='user', nullable=False))
    op.add_column('memories', sa.Column('tier', sa.String(16), server_default='long_term', nullable=False))
    op.add_column('memories', sa.Column('status', sa.String(16), server_default='active', nullable=False))
    op.add_column('memories', sa.Column('certainty', sa.String(16), server_default='stated', nullable=False))
    op.add_column('memories', sa.Column('confidence', sa.Float(), server_default='1.0', nullable=False))
    op.add_column('memories', sa.Column('version', sa.Integer(), server_default='1', nullable=False))
    op.add_column('memories', sa.Column('superseded_by_id', sa.Integer(), nullable=True))
    op.add_column('memories', sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('memories', _ts('updated_at'))
    op.create_foreign_key('fk_memories_workspace_id', 'memories', 'workspaces', ['workspace_id'], ['id'], ondelete='CASCADE')
    op.create_foreign_key('fk_memories_superseded_by_id', 'memories', 'memories', ['superseded_by_id'], ['id'], ondelete='SET NULL')

    op.execute("UPDATE memories SET scope = 'project' WHERE project_id IS NOT NULL")
    op.execute("UPDATE memories SET certainty = 'inferred', confidence = 0.8 WHERE source = 'agent'")

    op.drop_constraint('ck_memories_kind', 'memories', type_='check')
    op.create_check_constraint('ck_memories_kind', 'memories', f"kind IN ({KINDS})")
    op.create_check_constraint('ck_memories_scope', 'memories', "scope IN ('user','project','workspace','agent')")
    op.create_check_constraint('ck_memories_tier', 'memories', "tier IN ('short_term','long_term','episodic','semantic')")
    op.create_check_constraint('ck_memories_status', 'memories', "status IN ('active','superseded','archived')")
    op.create_check_constraint('ck_memories_certainty', 'memories', f"certainty IN ({CERT})")
    op.create_check_constraint('ck_memories_confidence', 'memories', "confidence >= 0 AND confidence <= 1")
    op.create_check_constraint(
        'ck_memories_scope_target', 'memories',
        "(scope <> 'workspace' OR workspace_id IS NOT NULL) "
        "AND (scope <> 'agent' OR agent_id IS NOT NULL) "
        "AND (scope <> 'project' OR project_id IS NOT NULL)",
    )
    op.create_index('ix_memories_user_status_scope', 'memories', ['user_id', 'status', 'scope'])
    op.create_index('ix_memories_workspace_id', 'memories', ['workspace_id'])
    op.create_index('ix_memories_expires_at', 'memories', ['expires_at'], postgresql_where=sa.text('expires_at IS NOT NULL'))

    op.create_table(
        'memory_versions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('kind', sa.String(24), nullable=False),
        sa.Column('certainty', sa.String(16), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('change_reason', sa.String(200), server_default='', nullable=False),
        sa.Column('changed_by', sa.String(16), server_default='user', nullable=False),
        _ts('created_at'),
        sa.UniqueConstraint('memory_id', 'version', name='uq_memory_versions_memory_version'),
    )
    op.create_index('ix_memory_versions_user_id', 'memory_versions', ['user_id'])

    op.create_table(
        'memory_sources',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('source_type', sa.String(24), nullable=False),
        sa.Column('source_id', sa.Integer(), nullable=True),
        sa.Column('source_ref', sa.String(500), nullable=True),
        sa.Column('excerpt', sa.Text(), nullable=True),
        _ts('created_at'),
        sa.CheckConstraint(f"source_type IN ({SOURCE_TYPES})", name='ck_memory_sources_type'),
    )
    op.create_index('ix_memory_sources_memory_id', 'memory_sources', ['memory_id'])
    op.create_index('ix_memory_sources_user_type_id', 'memory_sources', ['user_id', 'source_type', 'source_id'])

    op.create_table(
        'memory_conflicts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('other_memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('reason', sa.String(300), nullable=False),
        sa.Column('status', sa.String(16), server_default='open', nullable=False),
        _ts('detected_at'),
        _ts('resolved_at', nullable=True),
        sa.CheckConstraint('memory_id < other_memory_id', name='ck_memory_conflicts_order'),
        sa.CheckConstraint("status IN ('open','resolved','dismissed')", name='ck_memory_conflicts_status'),
        sa.UniqueConstraint('memory_id', 'other_memory_id', name='uq_memory_conflicts_pair'),
    )
    op.create_index('ix_memory_conflicts_user_status', 'memory_conflicts', ['user_id', 'status'])
    op.create_index('ix_memory_conflicts_other', 'memory_conflicts', ['other_memory_id'])

    op.create_table(
        'memory_settings',
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('auto_extract', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('short_term_ttl_hours', sa.Integer(), nullable=True),
        sa.Column('episodic_retention_days', sa.Integer(), nullable=True),
        _ts('updated_at'),
    )

    op.create_table(
        'kg_entities',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='CASCADE'), nullable=True),
        sa.Column('type', sa.String(24), server_default='concept', nullable=False),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('normalized_name', sa.String(200), nullable=False),
        sa.Column('description', sa.Text(), server_default='', nullable=False),
        sa.Column('status', sa.String(16), server_default='active', nullable=False),
        sa.Column('certainty', sa.String(16), server_default='inferred', nullable=False),
        sa.Column('confidence', sa.Float(), server_default='0.7', nullable=False),
        _ts('created_at'),
        _ts('updated_at'),
        sa.Column('search_tsv', sa.dialects.postgresql.TSVECTOR(),
                  sa.Computed("to_tsvector('simple', name || ' ' || description)", persisted=True)),
        sa.CheckConstraint(f"type IN ({ENTITY_TYPES})", name='ck_kg_entities_type'),
        sa.CheckConstraint("status IN ('active','archived')", name='ck_kg_entities_status'),
        sa.CheckConstraint(f"certainty IN ({CERT})", name='ck_kg_entities_certainty'),
        sa.CheckConstraint('confidence >= 0 AND confidence <= 1', name='ck_kg_entities_confidence'),
    )
    op.create_index('uq_kg_entities_identity', 'kg_entities',
                    ['user_id', sa.text('COALESCE(project_id, 0)'), 'type', 'normalized_name'], unique=True)
    op.create_index('ix_kg_entities_user_id_id', 'kg_entities', ['user_id', 'id'])
    op.create_index('ix_kg_entities_project_id', 'kg_entities', ['project_id'])
    op.create_index('ix_kg_entities_search_tsv', 'kg_entities', ['search_tsv'], postgresql_using='gin')

    op.create_table(
        'kg_relations',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('source_entity_id', sa.Integer(), sa.ForeignKey('kg_entities.id', ondelete='CASCADE'), nullable=False),
        sa.Column('target_entity_id', sa.Integer(), sa.ForeignKey('kg_entities.id', ondelete='CASCADE'), nullable=False),
        sa.Column('relation_type', sa.String(48), nullable=False),
        sa.Column('status', sa.String(16), server_default='active', nullable=False),
        sa.Column('certainty', sa.String(16), server_default='inferred', nullable=False),
        sa.Column('confidence', sa.Float(), server_default='0.7', nullable=False),
        _ts('created_at'),
        _ts('updated_at'),
        sa.CheckConstraint('source_entity_id <> target_entity_id', name='ck_kg_relations_no_self'),
        sa.CheckConstraint("status IN ('active','archived')", name='ck_kg_relations_status'),
        sa.CheckConstraint(f"certainty IN ({CERT})", name='ck_kg_relations_certainty'),
        sa.CheckConstraint('confidence >= 0 AND confidence <= 1', name='ck_kg_relations_confidence'),
    )
    op.create_index('uq_kg_relations_edge', 'kg_relations',
                    ['user_id', 'source_entity_id', 'target_entity_id', 'relation_type'], unique=True)
    op.create_index('ix_kg_relations_source', 'kg_relations', ['source_entity_id'])
    op.create_index('ix_kg_relations_target', 'kg_relations', ['target_entity_id'])

    op.create_table(
        'kg_evidence',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('entity_id', sa.Integer(), sa.ForeignKey('kg_entities.id', ondelete='CASCADE'), nullable=True),
        sa.Column('relation_id', sa.Integer(), sa.ForeignKey('kg_relations.id', ondelete='CASCADE'), nullable=True),
        sa.Column('memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='SET NULL'), nullable=True),
        sa.Column('source_type', sa.String(24), nullable=False),
        sa.Column('source_id', sa.Integer(), nullable=True),
        sa.Column('source_ref', sa.String(500), nullable=True),
        sa.Column('excerpt', sa.Text(), nullable=True),
        _ts('created_at'),
        sa.CheckConstraint(f"source_type IN ({SOURCE_TYPES})", name='ck_kg_evidence_type'),
        sa.CheckConstraint('(entity_id IS NOT NULL) <> (relation_id IS NOT NULL)', name='ck_kg_evidence_subject'),
    )
    op.create_index('ix_kg_evidence_entity_id', 'kg_evidence', ['entity_id'])
    op.create_index('ix_kg_evidence_relation_id', 'kg_evidence', ['relation_id'])
    op.create_index('ix_kg_evidence_user_source', 'kg_evidence', ['user_id', 'source_type', 'source_id'])
    op.create_index('ix_kg_evidence_memory_id', 'kg_evidence', ['memory_id'])

    op.create_table(
        'memory_entity_links',
        sa.Column('memory_id', sa.Integer(), sa.ForeignKey('memories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('entity_id', sa.Integer(), sa.ForeignKey('kg_entities.id', ondelete='CASCADE'), nullable=False),
        sa.PrimaryKeyConstraint('memory_id', 'entity_id', name='pk_memory_entity_links'),
    )
    op.create_index('ix_memory_entity_links_entity_id', 'memory_entity_links', ['entity_id'])


def downgrade() -> None:
    op.drop_table('memory_entity_links')
    op.drop_table('kg_evidence')
    op.drop_table('kg_relations')
    op.drop_table('kg_entities')
    op.drop_table('memory_settings')
    op.drop_table('memory_conflicts')
    op.drop_table('memory_sources')
    op.drop_table('memory_versions')
    op.drop_index('ix_memories_expires_at', table_name='memories')
    op.drop_index('ix_memories_workspace_id', table_name='memories')
    op.drop_index('ix_memories_user_status_scope', table_name='memories')
    for name in ('ck_memories_scope_target', 'ck_memories_confidence', 'ck_memories_certainty',
                 'ck_memories_status', 'ck_memories_tier', 'ck_memories_scope'):
        op.drop_constraint(name, 'memories', type_='check')
    op.execute("UPDATE memories SET kind = 'note' WHERE kind IN ('decision','episode')")
    op.drop_constraint('ck_memories_kind', 'memories', type_='check')
    op.create_check_constraint('ck_memories_kind', 'memories', "kind IN ('fact','preference','note','summary')")
    op.drop_constraint('fk_memories_superseded_by_id', 'memories', type_='foreignkey')
    op.drop_constraint('fk_memories_workspace_id', 'memories', type_='foreignkey')
    for col in ('updated_at', 'expires_at', 'superseded_by_id', 'version', 'confidence', 'certainty',
                'status', 'tier', 'scope', 'agent_id', 'workspace_id'):
        op.drop_column('memories', col)
