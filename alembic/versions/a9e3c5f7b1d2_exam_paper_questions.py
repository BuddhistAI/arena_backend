"""The questions of exam papers

Adds ``platform_exam_paper_version``, one row for each time the questions of
an exam paper were saved, and ``platform_evaluation.exam_papers``, the papers
an evaluation was made from. Existing evaluations stay as they were.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so both may already exist; each step checks first.

Revision ID: a9e3c5f7b1d2
Revises: c6f1a8e3d2b9
Create Date: 2026-12-22 06:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a9e3c5f7b1d2'
down_revision: Union[str, Sequence[str], None] = 'c6f1a8e3d2b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'platform_exam_paper_version'


def _has(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _has_column(table: str, column: str) -> bool:
    return _has(table) and column in {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _uuid():
    return postgresql.UUID(as_uuid=True) if op.get_bind().dialect.name == 'postgresql' else sa.String(36)


def upgrade() -> None:
    if not _has(TABLE):
        op.create_table(
            TABLE,
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('paper_id', sa.String(20), nullable=False),
            sa.Column('version', sa.Integer(), nullable=False),
            sa.Column('questions', sa.JSON(), nullable=False),
            sa.Column('checked', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('created_by', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('paper_id', 'version', name='uq_platform_exam_paper_version'),
        )
        op.create_index('ix_platform_exam_paper_version_paper_id', TABLE, ['paper_id'])
    if not _has_column('platform_evaluation', 'exam_papers'):
        op.add_column('platform_evaluation', sa.Column('exam_papers', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column('platform_evaluation', 'exam_papers'):
        op.drop_column('platform_evaluation', 'exam_papers')
    if _has(TABLE):
        op.drop_table(TABLE)
