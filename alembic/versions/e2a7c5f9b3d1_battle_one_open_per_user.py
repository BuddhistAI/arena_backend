"""Battle: one Open Battle per user, enforced by the database

A partial unique index on battle.user_id for Battles that are generating or
ready (Open Battles). Starting a Battle already refuses a second one with a
409; the index makes sure no path around that check can store two.

The app runs ``create_all`` when it starts, so the index may already exist
when this runs; then there is nothing to do.

Revision ID: e2a7c5f9b3d1
Revises: d8b2e6f4a1c7
Create Date: 2026-12-08 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e2a7c5f9b3d1'
down_revision: Union[str, Sequence[str], None] = 'd8b2e6f4a1c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = 'uq_battle_open_per_user'


def upgrade() -> None:
    existing = {index['name'] for index in sa.inspect(op.get_bind()).get_indexes('battle')}
    if INDEX in existing:
        return
    op.create_index(
        INDEX,
        'battle',
        ['user_id'],
        unique=True,
        postgresql_where=sa.text("status IN ('generating', 'ready')"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name='battle')
