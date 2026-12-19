"""Question source details: where an evaluation's questions come from

Adds ``platform_evaluation.source_details`` (tradition, monastery, college,
textbook tradition, subject, class, texts covered, exam type, compiler, year,
permission and notes for voters) and ``arena_question.details`` (what voters
see under each question: its text reference, topic and question type). Both
are nullable JSON and empty for every existing row.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so a column may already exist; each step checks first.

Revision ID: a7d4e2b9c1f3
Revises: c5e8a2d4f6b1
Create Date: 2026-12-19 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a7d4e2b9c1f3'
down_revision: Union[str, Sequence[str], None] = 'c5e8a2d4f6b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (('platform_evaluation', 'source_details'), ('arena_question', 'details'))


def _has(table: str, column: str) -> bool:
    return column in {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table, column in COLUMNS:
        if not _has(table, column):
            op.add_column(table, sa.Column(column, sa.JSON(), nullable=True))


def downgrade() -> None:
    for table, column in COLUMNS:
        if _has(table, column):
            op.drop_column(table, column)
