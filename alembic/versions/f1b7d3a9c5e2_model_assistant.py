"""Model assistant: source keys for matching, and the assistant's daily usage

Adds ``platform_evaluation.source_keys`` (lower-case English keys of the
source details, for model suggestions) and ``model_assistant_usage`` (the
platform-paid assistant's messages and cost per user per day).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column and table may already exist; each step
checks first.

Revision ID: f1b7d3a9c5e2
Revises: e7c3a9f5b1d8
Create Date: 2026-12-20 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'f1b7d3a9c5e2'
down_revision: Union[str, Sequence[str], None] = 'e7c3a9f5b1d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str, column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def _has_table(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    if not _has('platform_evaluation', 'source_keys'):
        op.add_column('platform_evaluation', sa.Column('source_keys', sa.JSON(), nullable=True))
    if not _has_table('model_assistant_usage'):
        op.create_table(
            'model_assistant_usage',
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id'), primary_key=True),
            sa.Column('day', sa.DateTime(), primary_key=True),
            sa.Column('messages', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('cost_usd', sa.Numeric(12, 6), nullable=False, server_default='0'),
        )


def downgrade() -> None:
    if _has_table('model_assistant_usage'):
        op.drop_table('model_assistant_usage')
    if _has('platform_evaluation', 'source_keys'):
        op.drop_column('platform_evaluation', 'source_keys')
