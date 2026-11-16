"""organizations, roles, invitations, policies, quotas, shares, SSO, MFA

Revision ID: f7c9e1a3b5d6
Revises: e5a7c9b1d3f4
Create Date: 2026-11-16

New tables plus three additive, nullable/defaulted columns:
workspaces.organization_id + visibility (existing rows -> NULL / 'private',
i.e. unchanged individual behaviour) and audit_logs.organization_id.
Adding a nullable column and a constant-default column is metadata-only on
PostgreSQL 16 (no table rewrite); the two new indexes are on columns that
are NULL everywhere at upgrade time. Downgrade drops the new columns and
tables (organization data is lost; personal workspaces are untouched).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f7c9e1a3b5d6'
down_revision: Union[str, None] = 'e5a7c9b1d3f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
NOW = sa.text('now()')


def _ts(name='created_at'):
    return sa.Column(name, sa.DateTime(timezone=True), server_default=NOW, nullable=False)


def upgrade() -> None:
    op.create_table(
        'organizations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('slug', sa.String(48), nullable=False),
        sa.Column('owner_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), server_default='active', nullable=False),
        sa.Column('require_mfa', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('session_max_age_hours', sa.Integer(), nullable=True),
        sa.Column('agent_policy_mode', sa.String(12), server_default='open', nullable=False),
        sa.Column('integration_policy_mode', sa.String(12), server_default='open', nullable=False),
        _ts(), _ts('updated_at'),
        sa.CheckConstraint("status IN ('active','suspended','deleted')", name='ck_organizations_status'),
        sa.CheckConstraint("agent_policy_mode IN ('open','allowlist')", name='ck_organizations_agent_policy'),
        sa.CheckConstraint("integration_policy_mode IN ('open','allowlist')", name='ck_organizations_integration_policy'),
        sa.CheckConstraint('session_max_age_hours IS NULL OR session_max_age_hours > 0', name='ck_organizations_session_age'),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('slug'),
    )
    op.create_table(
        'organization_members',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.String(16), nullable=False),
        _ts(),
        sa.CheckConstraint("role IN ('owner','admin','developer','member','viewer')", name='ck_organization_members_role'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('organization_id', 'user_id', name='uq_organization_members_org_user'),
    )
    op.create_index('ix_organization_members_user_id', 'organization_members', ['user_id'])
    op.create_table(
        'organization_invitations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('invitee_user_id', sa.Integer(), nullable=False),
        sa.Column('invited_by', sa.Integer(), nullable=True),
        sa.Column('role', sa.String(16), nullable=False),
        sa.Column('status', sa.String(12), server_default='pending', nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        _ts(),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending','accepted','declined','revoked','expired')", name='ck_org_invitations_status'),
        sa.CheckConstraint("role IN ('admin','developer','member','viewer')", name='ck_org_invitations_role'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invitee_user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invited_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_org_invitations_invitee', 'organization_invitations', ['invitee_user_id', 'status'])
    op.create_index(
        'uq_org_invitations_pending', 'organization_invitations', ['organization_id', 'invitee_user_id'],
        unique=True, postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        'organization_policy_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('subject', sa.String(120), nullable=False),
        _ts(),
        sa.CheckConstraint("kind IN ('agent','integration')", name='ck_org_policy_entries_kind'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('organization_id', 'kind', 'subject', name='uq_org_policy_entries'),
    )
    op.create_table(
        'organization_quotas',
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('monthly_token_limit', sa.BigInteger(), nullable=True),
        sa.Column('monthly_cost_limit_usd', sa.Numeric(12, 6), nullable=True),
        sa.Column('daily_message_limit', sa.Integer(), nullable=True),
        sa.Column('member_daily_message_limit', sa.Integer(), nullable=True),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        _ts('updated_at'),
        sa.CheckConstraint('monthly_token_limit IS NULL OR monthly_token_limit >= 0', name='ck_org_quota_tokens'),
        sa.CheckConstraint('monthly_cost_limit_usd IS NULL OR monthly_cost_limit_usd >= 0', name='ck_org_quota_cost'),
        sa.CheckConstraint('daily_message_limit IS NULL OR daily_message_limit >= 0', name='ck_org_quota_messages'),
        sa.CheckConstraint('member_daily_message_limit IS NULL OR member_daily_message_limit >= 0', name='ck_org_quota_member_messages'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('organization_id'),
    )
    op.create_table(
        'organization_shares',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('resource_type', sa.String(16), nullable=False),
        sa.Column('resource_id', sa.Integer(), nullable=False),
        sa.Column('shared_by', sa.Integer(), nullable=False),
        _ts(),
        sa.CheckConstraint("resource_type IN ('agent','workflow','goal','knowledge')", name='ck_org_shares_type'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['shared_by'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('organization_id', 'resource_type', 'resource_id', name='uq_org_shares_resource'),
    )
    op.create_index('ix_org_shares_owner', 'organization_shares', ['shared_by'])
    op.create_table(
        'organization_sso_configs',
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('issuer', sa.String(255), nullable=False),
        sa.Column('client_id', sa.String(255), nullable=False),
        sa.Column('client_secret_encrypted', sa.String(2048), nullable=False),
        sa.Column('allowed_email_domains', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('default_role', sa.String(16), server_default='member', nullable=False),
        sa.Column('enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        _ts('updated_at'),
        sa.CheckConstraint("default_role IN ('admin','developer','member','viewer')", name='ck_org_sso_role'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('organization_id'),
    )
    op.create_table(
        'sso_identities',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('subject', sa.String(255), nullable=False),
        sa.Column('email', sa.String(320), nullable=True),
        _ts(),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('organization_id', 'subject', name='uq_sso_identities_org_subject'),
    )
    op.create_index('ix_sso_identities_user_id', 'sso_identities', ['user_id'])
    op.create_table(
        'user_mfa',
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('secret_encrypted', sa.String(512), nullable=False),
        sa.Column('enabled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_used_step', sa.BigInteger(), nullable=True),
        sa.Column('recovery_code_hashes', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        _ts(),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id'),
    )

    op.add_column('workspaces', sa.Column('organization_id', sa.Integer(), nullable=True))
    op.add_column('workspaces', sa.Column('visibility', sa.String(16), server_default='private', nullable=False))
    op.create_foreign_key(
        'fk_workspaces_organization_id', 'workspaces', 'organizations', ['organization_id'], ['id'], ondelete='RESTRICT'
    )
    op.create_index('ix_workspaces_organization_id', 'workspaces', ['organization_id'])
    op.create_check_constraint('ck_workspaces_visibility', 'workspaces', "visibility IN ('private','organization')")
    op.create_check_constraint(
        'ck_workspaces_visibility_needs_org', 'workspaces', "organization_id IS NOT NULL OR visibility = 'private'"
    )
    op.add_column('audit_logs', sa.Column('organization_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_audit_logs_organization_id', 'audit_logs', 'organizations', ['organization_id'], ['id'], ondelete='RESTRICT'
    )
    op.create_index('ix_audit_logs_organization_id_id', 'audit_logs', ['organization_id', 'id'])


def downgrade() -> None:
    op.drop_index('ix_audit_logs_organization_id_id', table_name='audit_logs')
    op.drop_constraint('fk_audit_logs_organization_id', 'audit_logs', type_='foreignkey')
    op.drop_column('audit_logs', 'organization_id')
    op.drop_constraint('ck_workspaces_visibility_needs_org', 'workspaces', type_='check')
    op.drop_constraint('ck_workspaces_visibility', 'workspaces', type_='check')
    op.drop_index('ix_workspaces_organization_id', table_name='workspaces')
    op.drop_constraint('fk_workspaces_organization_id', 'workspaces', type_='foreignkey')
    op.drop_column('workspaces', 'visibility')
    op.drop_column('workspaces', 'organization_id')
    for table in ('user_mfa', 'sso_identities', 'organization_sso_configs', 'organization_shares',
                  'organization_quotas', 'organization_policy_entries', 'organization_invitations',
                  'organization_members', 'organizations'):
        op.drop_table(table)
