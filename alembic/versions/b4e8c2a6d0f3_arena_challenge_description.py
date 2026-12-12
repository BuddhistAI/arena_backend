"""Arena Challenge description: one line for its Human Eval card

Adds the optional ``arena_challenge.description``. Unlike the Arena Prompt it
can change at any time. Existing Arena Challenges get none.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column may already exist; the step checks first.

Revision ID: b4e8c2a6d0f3
Revises: f2d6b8a4c1e7
Create Date: 2026-12-12 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b4e8c2a6d0f3'
down_revision: Union[str, Sequence[str], None] = 'f2d6b8a4c1e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'arena_challenge'


def _has_description() -> bool:
    return any(c['name'] == 'description' for c in sa.inspect(op.get_bind()).get_columns(TABLE))


def upgrade() -> None:
    if not _has_description():
        op.add_column(TABLE, sa.Column('description', sa.String(), nullable=True))


def downgrade() -> None:
    if _has_description():
        op.drop_column(TABLE, 'description')
