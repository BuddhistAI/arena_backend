"""Texts that people correct, and who checks them

Adds ``platform_paper_text``, ``platform_paper_checker`` and the column
``platform_paper.writing_rules``, which is empty for papers that exist.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so parts may already exist; each step checks first.

Revision ID: b4d8f1a6c2e9
Revises: a1c5e9d3b7f2
Create Date: 2026-12-24 19:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'b4d8f1a6c2e9'
down_revision: Union[str, Sequence[str], None] = 'a1c5e9d3b7f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind())
    if 'writing_rules' not in {column['name'] for column in tables.get_columns('platform_paper')}:
        op.add_column('platform_paper', sa.Column('writing_rules', sa.Text(), nullable=False, server_default=''))
    if not tables.has_table('platform_paper_text'):
        op.create_table(
            'platform_paper_text',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('media', sa.Text(), nullable=False),
            sa.Column('text', sa.Text(), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('writer', sa.String(200), nullable=True),
            sa.Column('draft', sa.Text(), nullable=True),
            sa.Column('corrected_by', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.Column('revision', sa.Integer(), nullable=False),
            sa.Column('paper_version', sa.Integer(), nullable=True),
            sa.Column('check_status', sa.String(16), nullable=True),
            sa.Column('check_text', sa.Text(), nullable=True),
            sa.Column('checked_by', sa.String(), sa.ForeignKey('user.id'), nullable=True),
            sa.Column('checked_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('paper_id', 'media', name='uq_platform_paper_text'),
            sa.CheckConstraint("status IN ('started','done','unclear')", name='ck_platform_paper_text_status'),
            sa.CheckConstraint("check_status IN ('agreed','differs','settled')", name='ck_platform_paper_text_check'),
        )
        op.create_index('ix_platform_paper_text_paper_id', 'platform_paper_text', ['paper_id'])
    if not tables.has_table('platform_paper_checker'):
        op.create_table(
            'platform_paper_checker',
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), primary_key=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id'), primary_key=True),
            sa.Column('added_by', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_paper_checker')
    op.execute('DROP TABLE IF EXISTS platform_paper_text')
    op.execute('ALTER TABLE platform_paper DROP COLUMN IF EXISTS writing_rules')
