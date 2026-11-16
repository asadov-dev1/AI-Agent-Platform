"""marketplace ecosystem: publishers, listings, versions, installs, reviews,
moderation history, integration credentials, usage attribution

Revision ID: e5a7c9b1d3f4
Revises: d4f6a8b0c2e3
Create Date: 2026-11-16

New tables only; no existing row or table is altered, so the upgrade takes
no lock on live tables. Downgrade drops the new tables (marketplace data
is lost; custom agents / workflows already materialised for users stay).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'e5a7c9b1d3f4'
down_revision: Union[str, None] = 'd4f6a8b0c2e3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
NOW = sa.text('now()')


def _in(column, values):
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        'marketplace_publishers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('slug', sa.String(length=40), nullable=False),
        sa.Column('display_name', sa.String(length=80), nullable=False),
        sa.Column('website', sa.String(length=255), nullable=True),
        sa.Column('verified', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('suspended', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id'),
        sa.UniqueConstraint('slug'),
    )
    op.create_table(
        'marketplace_listings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('publisher_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('slug', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('summary', sa.String(length=200), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('category', sa.String(length=40), nullable=False),
        sa.Column('tags', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('pricing_model', sa.String(length=8), nullable=False),
        sa.Column('price_cents', sa.Integer(), server_default='0', nullable=False),
        sa.Column('currency', sa.String(length=3), server_default='USD', nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('published_version_id', sa.Integer(), nullable=True),
        sa.Column('install_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('rating_sum', sa.Integer(), server_default='0', nullable=False),
        sa.Column('rating_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['publisher_id'], ['marketplace_publishers.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('slug'),
        sa.CheckConstraint(_in('kind', ('agent', 'tool', 'workflow_template', 'integration')), name='ck_mp_listings_kind'),
        sa.CheckConstraint(_in('status', ('draft', 'published', 'suspended', 'removed')), name='ck_mp_listings_status'),
        sa.CheckConstraint(_in('pricing_model', ('free', 'paid')), name='ck_mp_listings_pricing'),
        sa.CheckConstraint(
            "(pricing_model = 'free' AND price_cents = 0) OR (pricing_model = 'paid' AND price_cents > 0)",
            name='ck_mp_listings_price_consistent'),
        sa.CheckConstraint('rating_count >= 0 AND install_count >= 0', name='ck_mp_listings_counters'),
    )
    op.create_index('ix_mp_listings_publisher_id_id', 'marketplace_listings', ['publisher_id', 'id'])
    op.create_index('ix_mp_listings_discovery', 'marketplace_listings', ['kind', 'category', 'install_count'],
                    postgresql_where=sa.text("status = 'published'"))
    op.create_table(
        'marketplace_versions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('changelog', sa.String(length=2000), nullable=False),
        sa.Column('capabilities', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('risk_level', sa.String(length=8), nullable=False),
        sa.Column('min_platform_version', sa.String(length=32), nullable=False),
        sa.Column('content', JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=True),
        sa.Column('review_note', sa.String(length=500), nullable=True),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('listing_id', 'version', name='uq_mp_versions_listing_version'),
        sa.CheckConstraint(_in('status', ('draft', 'in_review', 'approved', 'rejected', 'yanked')), name='ck_mp_versions_status'),
    )
    op.create_index('ix_mp_versions_status_id', 'marketplace_versions', ['status', 'id'])
    op.create_foreign_key('fk_mp_listings_published_version', 'marketplace_listings', 'marketplace_versions',
                          ['published_version_id'], ['id'], ondelete='SET NULL')
    op.create_table(
        'marketplace_installs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('version_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('granted_capabilities', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('config', JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('custom_agent_id', sa.Integer(), nullable=True),
        sa.Column('workflow_id', sa.Integer(), nullable=True),
        sa.Column('health_status', sa.String(length=16), nullable=True),
        sa.Column('health_checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('health_detail', sa.String(length=300), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['version_id'], ['marketplace_versions.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['custom_agent_id'], ['custom_agents.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'listing_id', name='uq_mp_installs_user_listing'),
        sa.CheckConstraint(_in('status', ('enabled', 'disabled', 'suspended')), name='ck_mp_installs_status'),
    )
    op.create_index('ix_mp_installs_listing_id', 'marketplace_installs', ['listing_id'])
    op.create_table(
        'marketplace_reviews',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('rating', sa.Integer(), nullable=False),
        sa.Column('body', sa.String(length=2000), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('listing_id', 'user_id', name='uq_mp_reviews_listing_user'),
        sa.CheckConstraint('rating BETWEEN 1 AND 5', name='ck_mp_reviews_rating'),
    )
    op.create_index('ix_mp_reviews_listing_id_id', 'marketplace_reviews', ['listing_id', 'id'])
    op.create_table(
        'marketplace_moderation_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('version_id', sa.Integer(), nullable=True),
        sa.Column('actor_user_id', sa.Integer(), nullable=True),
        sa.Column('action', sa.String(length=32), nullable=False),
        sa.Column('note', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['version_id'], ['marketplace_versions.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_mp_moderation_listing_id_id', 'marketplace_moderation_events', ['listing_id', 'id'])
    op.create_table(
        'marketplace_integration_credentials',
        sa.Column('install_id', sa.Integer(), nullable=False),
        sa.Column('auth_type', sa.String(length=16), nullable=False),
        sa.Column('ciphertext', sa.Text(), nullable=False),
        sa.Column('hint', sa.String(length=16), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['install_id'], ['marketplace_installs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('install_id'),
    )
    op.create_table(
        'marketplace_usage_events',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('version_id', sa.Integer(), nullable=True),
        sa.Column('publisher_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('event', sa.String(length=24), nullable=False),
        sa.Column('units', sa.Integer(), server_default='1', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['marketplace_listings.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['version_id'], ['marketplace_versions.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['publisher_id'], ['marketplace_publishers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_mp_usage_publisher_created', 'marketplace_usage_events', ['publisher_id', 'created_at'])
    op.create_index('ix_mp_usage_listing_created', 'marketplace_usage_events', ['listing_id', 'created_at'])


def downgrade() -> None:
    op.drop_table('marketplace_usage_events')
    op.drop_table('marketplace_integration_credentials')
    op.drop_table('marketplace_moderation_events')
    op.drop_table('marketplace_reviews')
    op.drop_table('marketplace_installs')
    op.drop_constraint('fk_mp_listings_published_version', 'marketplace_listings', type_='foreignkey')
    op.drop_table('marketplace_versions')
    op.drop_table('marketplace_listings')
    op.drop_table('marketplace_publishers')
