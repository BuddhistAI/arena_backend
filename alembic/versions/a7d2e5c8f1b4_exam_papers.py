"""Exam papers, and people and an AI judge grading the same answers

Adds ``platform_paper``, and on ``platform_evaluation`` the paper a test was
made from (``paper_id``, ``paper_version``) and whether people and an AI judge
grade the same saved answers (``shared_answers``, ``shared_run_id``). It only
adds; existing tests keep their values and behaviour.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table and columns may already exist; each step
checks first.

Revision ID: a7d2e5c8f1b4
Revises: c6f1a8e3d2b9
Create Date: 2026-12-22 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a7d2e5c8f1b4'
down_revision: Union[str, Sequence[str], None] = 'c6f1a8e3d2b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'platform_evaluation'


def _has(column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(TABLE))


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('platform_paper'):
        op.create_table(
            'platform_paper',
            sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column('owner_id', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('name', sa.String(180), nullable=False),
            sa.Column('description', sa.Text(), nullable=False),
            sa.Column('kind', sa.String(20), nullable=False),
            sa.Column('task', sa.String(80), nullable=False),
            sa.Column('input_language', sa.String(40), nullable=False),
            sa.Column('output_language', sa.String(40), nullable=False),
            sa.Column('access', sa.String(16), nullable=False),
            sa.Column('maker', sa.String(200), nullable=True),
            sa.Column('license', sa.String(200), nullable=True),
            sa.Column('rights_confirmed', sa.Boolean(), nullable=False),
            sa.Column('version', sa.Integer(), nullable=False),
            sa.Column('cases', sa.JSON(), nullable=False),
            sa.Column('facts', sa.JSON(), nullable=False),
            sa.Column('media_key', sa.Text(), nullable=True),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.CheckConstraint("kind IN ('written','translations','letters','pages','recordings','other')", name='ck_platform_paper_kind'),
            sa.CheckConstraint("access IN ('private','public')", name='ck_platform_paper_access'),
            sa.CheckConstraint("status IN ('active','deleted')", name='ck_platform_paper_status'),
        )
        op.create_index('ix_platform_paper_owner_id', 'platform_paper', ['owner_id'])
    if not _has('paper_id'):
        op.add_column(TABLE, sa.Column('paper_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=True))
        op.create_index('ix_platform_evaluation_paper_id', TABLE, ['paper_id'])
    if not _has('paper_version'):
        op.add_column(TABLE, sa.Column('paper_version', sa.Integer(), nullable=True))
    if not _has('shared_answers'):
        op.add_column(TABLE, sa.Column('shared_answers', sa.Boolean(), nullable=False, server_default=sa.text('false')))
    if not _has('shared_run_id'):
        op.add_column(TABLE, sa.Column('shared_run_id', postgresql.UUID(as_uuid=True), nullable=True))


def downgrade() -> None:
    for column in ('shared_run_id', 'shared_answers', 'paper_version'):
        if _has(column):
            op.drop_column(TABLE, column)
    if _has('paper_id'):
        op.drop_index('ix_platform_evaluation_paper_id', table_name=TABLE)
        op.drop_column(TABLE, 'paper_id')
    if sa.inspect(op.get_bind()).has_table('platform_paper'):
        op.drop_index('ix_platform_paper_owner_id', table_name='platform_paper')
        op.drop_table('platform_paper')
