"""Multiple-choice questions made from graded answers

Adds ``platform_choice_question`` and ``platform_paper.made_from``. The app
runs ``create_all`` when it starts, so the table may already exist.

Revision ID: e4a9c2d7f6b3
Revises: d1f6b3c8e5a2
Create Date: 2026-12-25 01:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'e4a9c2d7f6b3'
down_revision: Union[str, Sequence[str], None] = 'd1f6b3c8e5a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if 'made_from' not in {column['name'] for column in inspector.get_columns('platform_paper')}:
        op.add_column('platform_paper', sa.Column('made_from', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=True))
        op.create_index('ix_platform_paper_made_from', 'platform_paper', ['made_from'])
    if inspector.has_table('platform_choice_question'):
        return
    op.create_table(
        'platform_choice_question',
        sa.Column('id', UUID(as_uuid=True), primary_key=True),
        sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('point', sa.Text(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('choices', sa.JSON(), nullable=False),
        sa.Column('giveaway', sa.JSON(), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('confirmed_by', sa.String(), sa.ForeignKey('user.id'), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(), nullable=True),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('proposed','confirmed')", name='ck_platform_choice_question_status'),
    )
    op.create_index('ix_platform_choice_question_paper_id', 'platform_choice_question', ['paper_id'])


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_choice_question')
    op.execute('ALTER TABLE platform_paper DROP COLUMN IF EXISTS made_from')
