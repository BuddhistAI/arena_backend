"""Correct answers that people confirm, and other calls to AIs

Adds ``platform_key_answer``, ``platform_paper_task`` and
``platform_draft_run.purpose``. The app runs ``create_all`` when it starts,
so the tables may already exist.

Revision ID: d1f6b3c8e5a2
Revises: c7e2a9f4d1b8
Create Date: 2026-12-25 00:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'd1f6b3c8e5a2'
down_revision: Union[str, Sequence[str], None] = 'c7e2a9f4d1b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if 'purpose' not in {column['name'] for column in inspector.get_columns('platform_draft_run')}:
        op.add_column('platform_draft_run', sa.Column('purpose', sa.String(16), nullable=False, server_default='drafts'))
    if not inspector.has_table('platform_paper_task'):
        op.create_table(
            'platform_paper_task',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('run_id', UUID(as_uuid=True), sa.ForeignKey('platform_draft_run.id'), nullable=False),
            sa.Column('subject', sa.Text(), nullable=False),
            sa.Column('writer', sa.String(200), nullable=False),
            sa.Column('system', sa.Text(), nullable=False),
            sa.Column('prompt', sa.Text(), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('output', sa.Text(), nullable=True),
            sa.Column('problem', sa.String(40), nullable=True),
            sa.Column('most_usd', sa.Numeric(18, 8), nullable=False),
            sa.Column('cost_usd', sa.Numeric(18, 8), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.CheckConstraint("status IN ('waiting','running','done','failed')", name='ck_platform_paper_task_status'),
        )
        op.create_index('ix_platform_paper_task_paper_id', 'platform_paper_task', ['paper_id'])
        op.create_index('ix_platform_paper_task_run_id', 'platform_paper_task', ['run_id'])
    if not inspector.has_table('platform_key_answer'):
        op.create_table(
            'platform_key_answer',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('question', sa.Text(), nullable=False),
            sa.Column('tradition', sa.String(120), nullable=False),
            sa.Column('text', sa.Text(), nullable=False),
            sa.Column('guide', sa.JSON(), nullable=False),
            sa.Column('draft_id', UUID(as_uuid=True), sa.ForeignKey('platform_draft.id'), nullable=True),
            sa.Column('changes', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('confirmed_by', sa.String(), sa.ForeignKey('user.id'), nullable=True),
            sa.Column('confirmed_at', sa.DateTime(), nullable=True),
            sa.Column('revision', sa.Integer(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('paper_id', 'question', 'tradition', name='uq_platform_key_answer'),
            sa.CheckConstraint("status IN ('proposed','confirmed')", name='ck_platform_key_answer_status'),
        )
        op.create_index('ix_platform_key_answer_paper_id', 'platform_key_answer', ['paper_id'])


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_key_answer')
    op.execute('DROP TABLE IF EXISTS platform_paper_task')
    op.execute('ALTER TABLE platform_draft_run DROP COLUMN IF EXISTS purpose')
