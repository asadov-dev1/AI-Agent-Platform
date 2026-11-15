"""add_sandbox_tables_v2

Revision ID: cb7169dfb163
Revises: 04bbce1cafd7
Create Date: 2026-10-13 01:37:24.638374

Compatibility revision.

The original source of this revision duplicated the sandboxes and
sandbox_events DDL that 04bbce1cafd7 had already created. Applying it
after 04bbce1cafd7 can only fail with "relation already exists", so no
database could have applied it successfully on top of the restored
chain. The revision ID is retained so any database that recorded it does
not see a missing revision, but the DDL is intentionally a no-op.

The canonical sandbox schema is owned by 04bbce1cafd7. Keeping this
revision as a no-op preserves the historical revision graph without
recreating (or silently dropping) tables that already exist.
"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = 'cb7169dfb163'
down_revision: Union[str, None] = '04bbce1cafd7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
