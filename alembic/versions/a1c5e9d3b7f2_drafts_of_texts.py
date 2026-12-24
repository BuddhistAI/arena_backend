"""Drafts of the texts of recordings and page images, written by AIs

Adds ``platform_draft_run`` and ``platform_draft``. Nothing that exists
changes.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the tables may already exist; each step checks first.

Revision ID: a1c5e9d3b7f2
Revises: d8b2f6a4c1e7
Create Date: 2026-12-24 17:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = 'a1c5e9d3b7f2'
down_revision: Union[str, Sequence[str], None] = 'd8b2f6a4c1e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind())
    if not tables.has_table('platform_draft_run'):
        op.create_table(
            'platform_draft_run',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('created_by', sa.String(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('source', sa.String(16), nullable=False),
            sa.Column('key_version', sa.String(), nullable=True),
            sa.Column('models', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(20), nullable=False),
            sa.Column('cancel_requested', sa.Boolean(), nullable=False),
            sa.Column('budget_usd', sa.Numeric(18, 8), nullable=False),
            sa.Column('spent_usd', sa.Numeric(18, 8), nullable=False),
            sa.Column('unknown_usd', sa.Numeric(18, 8), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.Column('completed_at', sa.DateTime(), nullable=True),
            sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled','budget_exhausted')", name='ck_platform_draft_run_status'),
            sa.CheckConstraint("source IN ('personal','platform')", name='ck_platform_draft_run_source'),
        )
        for column in ('paper_id', 'created_by', 'status'):
            op.create_index(f'ix_platform_draft_run_{column}', 'platform_draft_run', [column])
    if not tables.has_table('platform_draft'):
        op.create_table(
            'platform_draft',
            sa.Column('id', UUID(as_uuid=True), primary_key=True),
            sa.Column('paper_id', UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
            sa.Column('run_id', UUID(as_uuid=True), sa.ForeignKey('platform_draft_run.id'), nullable=True),
            sa.Column('media', sa.Text(), nullable=False),
            sa.Column('writer', sa.String(200), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('output', sa.Text(), nullable=True),
            sa.Column('problem', sa.String(40), nullable=True),
            sa.Column('most_usd', sa.Numeric(18, 8), nullable=False),
            sa.Column('cost_usd', sa.Numeric(18, 8), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('paper_id', 'media', 'writer', name='uq_platform_draft'),
            sa.CheckConstraint("status IN ('waiting','running','done','failed')", name='ck_platform_draft_status'),
        )
        for column in ('paper_id', 'run_id'):
            op.create_index(f'ix_platform_draft_{column}', 'platform_draft', [column])


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS platform_draft')
    op.execute('DROP TABLE IF EXISTS platform_draft_run')
