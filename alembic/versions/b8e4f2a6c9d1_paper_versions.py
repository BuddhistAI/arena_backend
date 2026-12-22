"""Older versions of an exam paper

Adds ``platform_paper_version``. It only adds; a paper that never changed has
no rows there.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table may already exist; the step checks first.

Revision ID: b8e4f2a6c9d1
Revises: a7d2e5c8f1b4
Create Date: 2026-12-22 21:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'b8e4f2a6c9d1'
down_revision: Union[str, Sequence[str], None] = 'a7d2e5c8f1b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'platform_paper_version'


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('paper_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('platform_paper.id'), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('cases', sa.JSON(), nullable=False),
        sa.Column('facts', sa.JSON(), nullable=False),
        sa.Column('note', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('paper_id', 'version', name='uq_platform_paper_version'),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
