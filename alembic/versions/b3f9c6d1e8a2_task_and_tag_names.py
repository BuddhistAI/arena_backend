"""Task and tag names in each UI language

Adds ``platform_term``: for a task or context tag that evaluations store by
its key, its name in English, Tibetan, Simplified and Traditional Chinese.
Existing evaluations keep their task and tags as they are; a key with no row
is shown as written until someone adds its names.

The app runs ``create_all`` when it starts, so the table may already exist.

Revision ID: b3f9c6d1e8a2
Revises: a7d4e2b9c1f3
Create Date: 2026-12-19 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b3f9c6d1e8a2'
down_revision: Union[str, Sequence[str], None] = 'a7d4e2b9c1f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _exists() -> bool:
    return sa.inspect(op.get_bind()).has_table('platform_term')


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        'platform_term',
        sa.Column('kind', sa.String(10), primary_key=True),
        sa.Column('key', sa.String(80), primary_key=True),
        sa.Column('names', sa.JSON(), nullable=False),
        sa.Column('source_language', sa.String(10), nullable=True),
        sa.Column('created_by', sa.String(), sa.ForeignKey('user.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('task','tag')", name='ck_platform_term_kind'),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table('platform_term')
