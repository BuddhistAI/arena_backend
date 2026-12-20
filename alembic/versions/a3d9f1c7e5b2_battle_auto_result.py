"""Battle: results set without a voter, and each call's finish reason

Adds ``battle.auto_result`` (why the result was set without the starter's
Vote, e.g. ``no_visible_answer``) and ``battle.finish_reasons`` (each side's
finish reason per model call, retry included; admins only).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the columns may already exist; each step checks first.

Revision ID: a3d9f1c7e5b2
Revises: f1b7d3a9c5e2
Create Date: 2026-12-20 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a3d9f1c7e5b2'
down_revision: Union[str, Sequence[str], None] = 'f1b7d3a9c5e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str, column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    if not _has('battle', 'auto_result'):
        op.add_column('battle', sa.Column('auto_result', sa.String(), nullable=True))
    if not _has('battle', 'finish_reasons'):
        op.add_column('battle', sa.Column('finish_reasons', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has('battle', 'finish_reasons'):
        op.drop_column('battle', 'finish_reasons')
    if _has('battle', 'auto_result'):
        op.drop_column('battle', 'auto_result')
