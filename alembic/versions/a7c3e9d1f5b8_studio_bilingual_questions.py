"""Studio questions in both languages: an Arena Question's Tibetan version,
where it was uploaded in English, and when its translation was asked for.

Adds ``arena_question.text_bo`` and ``translation_started_at``, both
nullable. Existing questions are unchanged; their owners translate them from
the challenge card.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so a column may already exist; each step checks first.

Revision ID: a7c3e9d1f5b8
Revises: c2d7e9f4a1b6
Create Date: 2026-12-17 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a7c3e9d1f5b8'
down_revision: Union[str, Sequence[str], None] = 'c2d7e9f4a1b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'arena_question'
COLUMNS = {'text_bo': sa.String(), 'translation_started_at': sa.DateTime()}


def _columns() -> set:
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _columns()
    for name, kind in COLUMNS.items():
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    existing = _columns()
    for name in COLUMNS:
        if name in existing:
            op.drop_column(TABLE, name)
