"""Arena skill scripts: let a Battle's models run the skill's scripts

Adds ``arena_challenge.scripts_enabled`` (false for every existing Arena
Challenge) and the optional ``battle.script_runs`` (JSON): what each side ran.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the columns may already exist; each step checks first.

Revision ID: f4a7c2e9b6d1
Revises: d0f4b6a8c2e5
Create Date: 2026-12-15 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'f4a7c2e9b6d1'
down_revision: Union[str, Sequence[str], None] = 'd0f4b6a8c2e5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    if not _has_column('arena_challenge', 'scripts_enabled'):
        op.add_column(
            'arena_challenge',
            sa.Column('scripts_enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if not _has_column('battle', 'script_runs'):
        op.add_column('battle', sa.Column('script_runs', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column('battle', 'script_runs'):
        op.drop_column('battle', 'script_runs')
    if _has_column('arena_challenge', 'scripts_enabled'):
        op.drop_column('arena_challenge', 'scripts_enabled')
