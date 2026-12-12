"""Battle skip and note: an evaluator can move on without voting, and leave
a note with a Vote or a Skip

Adds ``battle.note`` and the ``skipped`` status (the status check is
recreated to allow it).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column may already exist; the step checks first.

Revision ID: c8a4e6f2b1d9
Revises: b4e8c2a6d0f3
Create Date: 2026-12-12 16:40:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c8a4e6f2b1d9'
down_revision: Union[str, Sequence[str], None] = 'b4e8c2a6d0f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'battle'
CHECK = 'ck_battle_status'
WITH_SKIPPED = "status IN ('generating', 'ready', 'voted', 'failed', 'skipped')"
WITHOUT_SKIPPED = "status IN ('generating', 'ready', 'voted', 'failed')"


def _has_note() -> bool:
    return any(c['name'] == 'note' for c in sa.inspect(op.get_bind()).get_columns(TABLE))


def _has_check() -> bool:
    return any(c['name'] == CHECK for c in sa.inspect(op.get_bind()).get_check_constraints(TABLE))


def upgrade() -> None:
    if not _has_note():
        op.add_column(TABLE, sa.Column('note', sa.String(), nullable=True))
    if _has_check():
        op.drop_constraint(CHECK, TABLE, type_='check')
    op.create_check_constraint(CHECK, TABLE, WITH_SKIPPED)


def downgrade() -> None:
    op.execute("UPDATE battle SET status = 'failed' WHERE status = 'skipped'")
    if _has_check():
        op.drop_constraint(CHECK, TABLE, type_='check')
    op.create_check_constraint(CHECK, TABLE, WITHOUT_SKIPPED)
    if _has_note():
        op.drop_column(TABLE, 'note')
