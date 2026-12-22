"""Gaps (what AI gets wrong) and offers to help with them

Adds ``platform_gap`` (public unless a draft; written by the team) and
``platform_gap_offer`` (offers to help, read only by administrators).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the tables may already exist; each step checks first.

Revision ID: c3f7a9e1d5b2
Revises: b8e4f2a6c9d1
Create Date: 2026-12-23 04:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'c3f7a9e1d5b2'
down_revision: Union[str, Sequence[str], None] = 'b8e4f2a6c9d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _uuid():
    return postgresql.UUID(as_uuid=True) if op.get_bind().dialect.name == 'postgresql' else sa.String(36)


def upgrade() -> None:
    if not _has('platform_gap'):
        op.create_table(
            'platform_gap',
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('reference', sa.String(16), nullable=False, unique=True),
            sa.Column('title', sa.String(200), nullable=False),
            sa.Column('description', sa.Text(), nullable=False),
            sa.Column('task', sa.String(20), nullable=False),
            sa.Column('language', sa.String(200), nullable=True),
            sa.Column('tradition', sa.String(200), nullable=True),
            sa.Column('status', sa.String(16), nullable=False, server_default='draft'),
            sa.Column('filled_by', sa.String(200), nullable=True),
            sa.Column('filled_by_agreed', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('filled_by_consent', sa.String(500), nullable=True),
            sa.Column('links', sa.JSON(), nullable=False),
            sa.Column('links_checked', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('note', sa.Text(), nullable=True),
            sa.Column('test_id', sa.String(100), nullable=True),
            sa.Column('retest_id', sa.String(100), nullable=True),
            sa.Column('translations', sa.JSON(), nullable=False),
            sa.Column('report_refs', sa.JSON(), nullable=False),
            sa.Column('created_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False, index=True),
            sa.Column('updated_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.CheckConstraint("status IN ('draft','confirmed','writing','retested')", name='ck_platform_gap_status'),
            sa.CheckConstraint("task IN ('knowledge','translation','transcription','other')", name='ck_platform_gap_task'),
        )
    if not _has('platform_gap_offer'):
        op.create_table(
            'platform_gap_offer',
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('reference', sa.String(16), nullable=False, unique=True),
            sa.Column('gap_id', _uuid(), sa.ForeignKey('platform_gap.id', ondelete='CASCADE'), nullable=False, index=True),
            sa.Column('message', sa.Text(), nullable=False),
            sa.Column('contact', sa.String(320), nullable=True),
            sa.Column('ui_language', sa.String(10), nullable=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False, index=True),
        )


def downgrade() -> None:
    for table in ('platform_gap_offer', 'platform_gap'):
        if _has(table):
            op.drop_table(table)
