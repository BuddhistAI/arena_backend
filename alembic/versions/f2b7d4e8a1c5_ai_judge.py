"""An AI judge for single answers

Adds ``platform_ai_judge`` and ``platform_judge_grade``. The app runs
``create_all`` when it starts, so they may already exist.

Revision ID: f2b7d4e8a1c5
Revises: e4a9c2d7f6b3
Create Date: 2026-12-25 02:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'f2b7d4e8a1c5'
down_revision: Union[str, Sequence[str], None] = 'e4a9c2d7f6b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('platform_ai_judge'):
        op.create_table(
            'platform_ai_judge',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('model_id', sa.String(200), nullable=False),
            sa.Column('name', sa.String(200), nullable=False),
            sa.Column('with_key', sa.Boolean(), nullable=False),
            sa.Column('version', sa.Integer(), nullable=False),
            sa.Column('created_by', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('used_by', sa.String(), sa.ForeignKey('user.id'), nullable=True),
            sa.Column('used_at', sa.DateTime(), nullable=True),
            sa.Column('agreement', sa.JSON(), nullable=True),
        )
        op.create_index('ix_platform_ai_judge_paper_id', 'platform_ai_judge', ['paper_id'])
    if not inspector.has_table('platform_judge_grade'):
        op.create_table(
            'platform_judge_grade',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('judge_id', UUID(as_uuid=True), sa.ForeignKey('platform_ai_judge.id'), nullable=False),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('draft_id', UUID(as_uuid=True), sa.ForeignKey('platform_draft.id'), nullable=False),
            sa.Column('score', sa.Integer(), nullable=False),
            sa.Column('verdict', sa.String(16), nullable=False),
            sa.Column('reason', sa.Text(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('judge_id', 'draft_id', name='uq_platform_judge_grade'),
            sa.CheckConstraint('score BETWEEN 0 AND 100', name='ck_platform_judge_grade_score'),
            sa.CheckConstraint("verdict IN ('correct','partly','wrong')", name='ck_platform_judge_grade_verdict'),
        )
        op.create_index('ix_platform_judge_grade_paper_id', 'platform_judge_grade', ['paper_id'])


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_judge_grade')
    op.execute('DROP TABLE IF EXISTS platform_ai_judge')
