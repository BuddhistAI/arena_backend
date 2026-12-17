"""Battle response notes: an evaluator's comments on words they selected in a
Battle's responses

Adds the ``battle_response_note`` table. Existing Battles have none; their
``battle.note`` is unchanged.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table may already exist; the step checks first.

Revision ID: f3b9d1c7e5a2
Revises: a7c3e9d1f5b8
Create Date: 2026-12-17 13:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f3b9d1c7e5a2'
down_revision: Union[str, Sequence[str], None] = 'a7c3e9d1f5b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'battle_response_note'


def _exists() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        TABLE,
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('battle_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('side', sa.String(), nullable=False),
        sa.Column('version', sa.String(), nullable=False),
        sa.Column('start_offset', sa.Integer(), nullable=False),
        sa.Column('end_offset', sa.Integer(), nullable=False),
        sa.Column('quote', sa.String(), nullable=False),
        sa.Column('comment', sa.String(), nullable=False),
        sa.Column('comment_before_edit', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name='pk_battle_response_note'),
        sa.ForeignKeyConstraint(
            ['battle_id'], ['battle.id'], name='fk_battle_response_note_battle', ondelete='CASCADE'
        ),
        sa.CheckConstraint("side IN ('a', 'b')", name='ck_battle_response_note_side'),
        sa.CheckConstraint("version IN ('original', 'translated')", name='ck_battle_response_note_version'),
        sa.CheckConstraint(
            'start_offset >= 0 AND end_offset > start_offset', name='ck_battle_response_note_range'
        ),
    )
    op.create_index('ix_battle_response_note_battle_id', TABLE, ['battle_id'])


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
