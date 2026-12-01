"""usage_records survive conversation deletion

Revision ID: a1c3e5f7b9d2
Revises: e5f7a9b1c3d4
Create Date: 2026-12-01

``DELETE /api/v1/conversations/{id}`` removes a conversation and its
messages. ``usage_records.conversation_id`` / ``message_id`` were
ON DELETE CASCADE, so deleting a conversation would also erase the usage
it consumed: quota checks sum usage_records, so a user could reset their
monthly quota (and billing would lose metered usage) by deleting chats.
Both FKs become ON DELETE SET NULL; the usage row keeps user_id, model,
tokens and cost.

Operational impact: drop/re-add of two FKs on usage_records. Re-adding a
FK validates existing rows under SHARE ROW EXCLUSIVE locks on
usage_records, conversations and messages; the columns already satisfy
the constraint, so this is a single validating scan.
Downgrade restores CASCADE (rows whose references were nulled stay NULL).
"""
from alembic import op

revision = "a1c3e5f7b9d2"
down_revision = "e5f7a9b1c3d4"
branch_labels = None
depends_on = None

_FKS = (
    ("usage_records_conversation_id_fkey", "conversations", "conversation_id"),
    ("usage_records_message_id_fkey", "messages", "message_id"),
)


def _recreate(ondelete: str) -> None:
    for name, target, column in _FKS:
        op.drop_constraint(name, "usage_records", type_="foreignkey")
        op.create_foreign_key(
            name, "usage_records", target, [column], ["id"], ondelete=ondelete
        )


def upgrade() -> None:
    _recreate("SET NULL")


def downgrade() -> None:
    _recreate("CASCADE")
