"""Arena Challenge skill source: an Arena Prompt imported from GitHub

Adds the optional ``arena_challenge.skill_source`` (JSON): the skill folder
an Arena Prompt was imported from, pinned to one commit. Existing Arena
Challenges have written prompts and get none.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column may already exist; the step checks first.

Revision ID: e3c7a9f1b5d2
Revises: d2b6f8a0c4e7
Create Date: 2026-12-14 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e3c7a9f1b5d2'
down_revision: Union[str, Sequence[str], None] = 'd2b6f8a0c4e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'arena_challenge'
COLUMN = 'skill_source'


def _has_column() -> bool:
    return any(c['name'] == COLUMN for c in sa.inspect(op.get_bind()).get_columns(TABLE))


def upgrade() -> None:
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
