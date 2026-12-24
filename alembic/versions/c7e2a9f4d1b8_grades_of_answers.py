"""Grades that people give to single answers

Adds ``platform_answer_grade``. The app runs ``create_all`` when it starts,
so the table may already exist.

Revision ID: c7e2a9f4d1b8
Revises: b4d8f1a6c2e9
Create Date: 2026-12-24 23:55:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'c7e2a9f4d1b8'
down_revision: Union[str, Sequence[str], None] = 'b4d8f1a6c2e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('platform_answer_grade'):
        return
    op.create_table(
        'platform_answer_grade',
        sa.Column('id', UUID(as_uuid=True), primary_key=True),
        sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
        sa.Column('draft_id', UUID(as_uuid=True), sa.ForeignKey('platform_draft.id'), nullable=False),
        sa.Column('user_id', sa.String(), sa.ForeignKey('user.id'), nullable=False),
        sa.Column('score', sa.Integer(), nullable=True),
        sa.Column('verdict', sa.String(16), nullable=True),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('marks', sa.JSON(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('draft_id', 'user_id', name='uq_platform_answer_grade'),
        sa.CheckConstraint('score BETWEEN 0 AND 100', name='ck_platform_answer_grade_score'),
        sa.CheckConstraint("verdict IN ('correct','partly','wrong')", name='ck_platform_answer_grade_verdict'),
    )
    op.create_index('ix_platform_answer_grade_paper_id', 'platform_answer_grade', ['paper_id'])


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_answer_grade')
