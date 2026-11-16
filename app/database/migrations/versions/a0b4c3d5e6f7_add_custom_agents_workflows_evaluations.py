"""add custom agents (marketplace), workflows and evaluations

Revision ID: a0b4c3d5e6f7
Revises: f9a3b2c4d5e6
Create Date: 2026-11-15

Six new tables, no change to existing ones:

* ``custom_agents`` / ``agent_installs`` -- user-defined agents and the
  marketplace installs of published ones.
* ``workflows`` / ``workflow_runs`` -- multi-agent pipelines and their
  runs (each run snapshots the definition it executes).
* ``evaluation_suites`` / ``evaluation_runs`` -- benchmark suites and
  scored runs.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a0b4c3d5e6f7'
down_revision: Union[str, None] = 'f9a3b2c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('custom_agents',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('system_prompt', sa.Text(), nullable=False),
    sa.Column('allowed_tool_ids', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('default_model', sa.String(length=128), nullable=True),
    sa.Column('visibility', sa.String(length=16), nullable=False),
    sa.Column('review_status', sa.String(length=16), nullable=False),
    sa.Column('review_note', sa.String(length=500), nullable=True),
    sa.Column('install_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("review_status IN ('none','pending','approved','rejected')", name='ck_custom_agents_review_status'),
    sa.CheckConstraint("visibility IN ('private','public')", name='ck_custom_agents_visibility'),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_custom_agents_marketplace', 'custom_agents', ['install_count', 'id'], unique=False, postgresql_where=sa.text("visibility = 'public' AND review_status = 'approved'"))
    op.create_index('ix_custom_agents_owner_id_id', 'custom_agents', ['owner_id', 'id'], unique=False)
    op.create_index('ix_custom_agents_pending_review', 'custom_agents', ['id'], unique=False, postgresql_where=sa.text("review_status = 'pending'"))
    op.create_table('agent_installs',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('agent_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_id'], ['custom_agents.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'agent_id')
    )
    op.create_index('ix_agent_installs_agent_id', 'agent_installs', ['agent_id'], unique=False)
    op.create_table('workflows',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=True),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.String(length=1000), nullable=False),
    sa.Column('definition', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('is_enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('schedule_interval_minutes', sa.Integer(), nullable=True),
    sa.Column('schedule_input', sa.Text(), nullable=True),
    sa.Column('next_run_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('schedule_interval_minutes IS NULL OR schedule_interval_minutes >= 5', name='ck_workflows_schedule_interval_minutes'),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_workflows_due', 'workflows', ['next_run_at'], unique=False, postgresql_where=sa.text('is_enabled AND next_run_at IS NOT NULL'))
    op.create_index('ix_workflows_owner_id_id', 'workflows', ['owner_id', 'id'], unique=False)
    op.create_table('workflow_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('trigger', sa.String(length=16), nullable=False),
    sa.Column('input', sa.Text(), nullable=False),
    sa.Column('definition', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('step_results', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('output', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('total_tokens', sa.Integer(), server_default='0', nullable=False),
    sa.Column('cost_usd', sa.String(length=32), server_default='0.000000', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled')", name='ck_workflow_runs_status'),
    sa.CheckConstraint("trigger IN ('manual','schedule')", name='ck_workflow_runs_trigger'),
    sa.ForeignKeyConstraint(['job_id'], ['background_jobs.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_workflow_runs_user_id_id', 'workflow_runs', ['user_id', 'id'], unique=False)
    op.create_index('ix_workflow_runs_workflow_id_id', 'workflow_runs', ['workflow_id', 'id'], unique=False)
    op.create_table('evaluation_suites',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.String(length=1000), nullable=False),
    sa.Column('cases', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_evaluation_suites_owner_id_id', 'evaluation_suites', ['owner_id', 'id'], unique=False)
    op.create_table('evaluation_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('suite_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.Integer(), nullable=True),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('model', sa.String(length=128), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('cases', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('results', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('score', sa.Numeric(precision=5, scale=4), nullable=True),
    sa.Column('passed_cases', sa.Integer(), server_default='0', nullable=False),
    sa.Column('total_cases', sa.Integer(), server_default='0', nullable=False),
    sa.Column('total_tokens', sa.Integer(), server_default='0', nullable=False),
    sa.Column('cost_usd', sa.String(length=32), server_default='0.000000', nullable=False),
    sa.Column('avg_latency_ms', sa.Integer(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled')", name='ck_evaluation_runs_status'),
    sa.ForeignKeyConstraint(['job_id'], ['background_jobs.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['suite_id'], ['evaluation_suites.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_evaluation_runs_suite_id_id', 'evaluation_runs', ['suite_id', 'id'], unique=False)
    op.create_index('ix_evaluation_runs_user_id_id', 'evaluation_runs', ['user_id', 'id'], unique=False)


def downgrade() -> None:
    op.drop_table('evaluation_runs')
    op.drop_table('evaluation_suites')
    op.drop_table('workflow_runs')
    op.drop_table('workflows')
    op.drop_table('agent_installs')
    op.drop_table('custom_agents')
