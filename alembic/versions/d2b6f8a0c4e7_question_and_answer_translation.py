"""Question and answer translation: an Arena Question's English version, and a
Battle's source text and outputs translated back

Adds ``arena_question.text_en``, ``translated_by`` and ``translation_error``,
and ``battle.source_text``, ``output_a_translated``, ``output_b_translated``
and ``output_translation_error``, all nullable. Questions already uploaded
are marked as not translated yet, for "Translate missing".

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so a column may already exist; each step checks first.

Revision ID: d2b6f8a0c4e7
Revises: c8a4e6f2b1d9
Create Date: 2026-12-12 21:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd2b6f8a0c4e7'
down_revision: Union[str, Sequence[str], None] = 'c8a4e6f2b1d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = {
    'arena_question': ('text_en', 'translated_by', 'translation_error'),
    'battle': ('source_text', 'output_a_translated', 'output_b_translated', 'output_translation_error'),
}


def _columns(table: str) -> set:
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


NOT_TRANSLATED_YET = "Uploaded before questions were translated; use Translate missing."


def upgrade() -> None:
    for table, names in COLUMNS.items():
        existing = _columns(table)
        for name in names:
            if name not in existing:
                op.add_column(table, sa.Column(name, sa.String(), nullable=True))
    # Questions uploaded before this have no translation on its way: show
    # them as needing one, so "Translate missing" picks them up.
    op.execute(
        sa.text(
            "UPDATE arena_question SET translation_error = :reason WHERE text_en IS NULL AND translation_error IS NULL"
        ).bindparams(reason=NOT_TRANSLATED_YET)
    )


def downgrade() -> None:
    for table, names in COLUMNS.items():
        existing = _columns(table)
        for name in names:
            if name in existing:
                op.drop_column(table, name)
