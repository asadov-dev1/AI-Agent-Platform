"""workflow builder: templates, webhook/event/chain triggers

Revision ID: b8d2e4f6a1c3
Revises: a7c1d9e2b4f6
Create Date: 2026-11-16

Adds nullable/defaulted columns to ``workflows`` (no table rewrite on
PostgreSQL 16) and widens the ``workflow_runs.trigger`` CHECK to allow
``webhook``, ``event`` and ``chain`` (brief ACCESS EXCLUSIVE lock; the new
constraint is a superset, so existing rows remain valid). Older
application versions ignore the new columns.
"""
import sqlalchemy as sa
from alembic import op

revision = "b8d2e4f6a1c3"
down_revision = "a7c1d9e2b4f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflows", sa.Column("is_template", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("workflows", sa.Column("webhook_secret_hash", sa.String(64), nullable=True))
    op.add_column("workflows", sa.Column("trigger_event", sa.String(64), nullable=True))
    op.add_column(
        "workflows",
        sa.Column("chain_source_id", sa.Integer(), sa.ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("workflows", sa.Column("chain_on", sa.String(16), nullable=True))
    op.create_check_constraint(
        "ck_workflows_chain_on", "workflows", "chain_on IS NULL OR chain_on IN ('completed','failed','any')"
    )
    op.create_index("ix_workflows_chain_source_id", "workflows", ["chain_source_id"])
    op.create_index("ix_workflows_owner_event", "workflows", ["owner_id", "trigger_event"])
    op.create_index("ux_workflows_webhook_secret_hash", "workflows", ["webhook_secret_hash"], unique=True)
    op.drop_constraint("ck_workflow_runs_trigger", "workflow_runs", type_="check")
    op.create_check_constraint(
        "ck_workflow_runs_trigger",
        "workflow_runs",
        "trigger IN ('manual','schedule','goal','webhook','event','chain')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM workflow_runs WHERE trigger IN ('webhook','event','chain')")
    op.drop_constraint("ck_workflow_runs_trigger", "workflow_runs", type_="check")
    op.create_check_constraint("ck_workflow_runs_trigger", "workflow_runs", "trigger IN ('manual','schedule','goal')")
    op.drop_index("ux_workflows_webhook_secret_hash", "workflows")
    op.drop_index("ix_workflows_owner_event", "workflows")
    op.drop_index("ix_workflows_chain_source_id", "workflows")
    op.drop_constraint("ck_workflows_chain_on", "workflows", type_="check")
    for col in ("chain_on", "chain_source_id", "trigger_event", "webhook_secret_hash", "is_template"):
        op.drop_column("workflows", col)
