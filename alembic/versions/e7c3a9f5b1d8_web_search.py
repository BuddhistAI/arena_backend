"""Web search: a Settings choice per user, and the web pages Battles cite

Adds ``user.web_search`` (on by default, so every existing user starts with
it on) and ``battle.citations``.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the columns may already exist; each step checks first.

Revision ID: e7c3a9f5b1d8
Revises: d6a2c4e8b1f0
Create Date: 2026-12-20 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e7c3a9f5b1d8'
down_revision: Union[str, Sequence[str], None] = 'd6a2c4e8b1f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str, column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    if not _has('user', 'web_search'):
        op.add_column('user', sa.Column('web_search', sa.Boolean(), nullable=False, server_default=sa.true()))
    if not _has('battle', 'citations'):
        op.add_column('battle', sa.Column('citations', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has('battle', 'citations'):
        op.drop_column('battle', 'citations')
    if _has('user', 'web_search'):
        op.drop_column('user', 'web_search')
