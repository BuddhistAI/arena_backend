"""Arena Model Pool: the arena_model table

The Zero-shot Arena draws Battles from Arena Models that admins pick by hand
from OpenRouter's list (ADR 0004). An Arena Model is keyed by its OpenRouter
id and is never deleted, so every Rating keeps a name.

The app runs ``create_all`` when it starts, so the table may already exist
when this runs; then there is nothing to do.

Revision ID: a1d4c7e2b9f0
Revises: a8c4e1f6b2d9
Create Date: 2026-12-08 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a1d4c7e2b9f0'
down_revision: Union[str, Sequence[str], None] = 'a8c4e1f6b2d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('arena_model'):
        return
    op.create_table(
        'arena_model',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('display_name', sa.String(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('added_by', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['added_by'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('arena_model')
