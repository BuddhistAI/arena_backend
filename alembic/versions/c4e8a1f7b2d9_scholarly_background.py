"""Scholarly background on the user's profile

Adds ``user_scholar_profile`` (background, title, languages, expertise and
whether it is shared) and ``user_scholar_education`` (one row per school).
Both are removed with the user. Nobody has a background until they add one.

The app runs ``create_all`` when it starts, so the tables may already exist.

Revision ID: c4e8a1f7b2d9
Revises: b3f9c6d1e8a2
Create Date: 2026-12-19 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c4e8a1f7b2d9'
down_revision: Union[str, Sequence[str], None] = 'b3f9c6d1e8a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    if not _has('user_scholar_profile'):
        op.create_table(
            'user_scholar_profile',
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True),
            sa.Column('background', sa.String(20), nullable=True),
            sa.Column('title', sa.String(40), nullable=True),
            sa.Column('languages', sa.JSON(), nullable=False),
            sa.Column('expertise', sa.JSON(), nullable=False),
            sa.Column('public', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
        )
    if not _has('user_scholar_education'):
        op.create_table(
            'user_scholar_education',
            sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
            sa.Column('position', sa.Integer(), nullable=False),
            sa.Column('institution_type', sa.String(20), nullable=True),
            sa.Column('name', sa.String(120), nullable=False),
            sa.Column('tradition', sa.String(20), nullable=True),
            sa.Column('degree', sa.String(80), nullable=True),
        )
        op.create_index('ix_user_scholar_education_user_id', 'user_scholar_education', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_user_scholar_education_user_id', table_name='user_scholar_education')
    op.drop_table('user_scholar_education')
    op.drop_table('user_scholar_profile')
