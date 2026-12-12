"""Arena Questions: preset questions for an Arena Challenge

Adds ``arena_question`` (an Arena Challenge's preset questions, numbered in
the order they were added) and ``battle.question_id`` (the question a Battle
was given; null where users type the input text).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table, column and index may already exist; each step
checks first.

Revision ID: a3d7f1c9e5b8
Revises: e9b4d2a6c8f1
Create Date: 2026-12-12 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a3d7f1c9e5b8'
down_revision: Union[str, Sequence[str], None] = 'e9b4d2a6c8f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

QUESTION = 'arena_question'
BATTLE = 'battle'
BATTLE_FK = 'fk_battle_question'
BATTLE_INDEX = 'ix_battle_question_id'


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _inspector().has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c['name'] == column for c in _inspector().get_columns(table))


def _has_index(table: str, index: str) -> bool:
    return any(i['name'] == index for i in _inspector().get_indexes(table))


def _has_foreign_key(table: str, name: str) -> bool:
    return any(fk['name'] == name for fk in _inspector().get_foreign_keys(table))


def upgrade() -> None:
    if not _has_table(QUESTION):
        op.create_table(
            QUESTION,
            sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column('arena_challenge_id', postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column('number', sa.Integer(), nullable=False),
            sa.Column('text', sa.String(), nullable=False),
            sa.Column('added_by', sa.String(), nullable=False),
            sa.Column('added_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('id', name='pk_arena_question'),
            sa.UniqueConstraint('arena_challenge_id', 'number', name='uq_arena_question_number'),
            sa.ForeignKeyConstraint(
                ['arena_challenge_id'],
                ['arena_challenge.id'],
                name='fk_arena_question_arena_challenge',
                ondelete='CASCADE',
            ),
            sa.ForeignKeyConstraint(['added_by'], ['user.id'], name='fk_arena_question_added_by'),
        )
        op.create_index('ix_arena_question_arena_challenge_id', QUESTION, ['arena_challenge_id'])
    if not _has_column(BATTLE, 'question_id'):
        op.add_column(BATTLE, sa.Column('question_id', postgresql.UUID(as_uuid=True), nullable=True))
    if not _has_foreign_key(BATTLE, BATTLE_FK):
        op.create_foreign_key(BATTLE_FK, BATTLE, QUESTION, ['question_id'], ['id'])
    if not _has_index(BATTLE, BATTLE_INDEX):
        op.create_index(BATTLE_INDEX, BATTLE, ['question_id'])


def downgrade() -> None:
    if _has_index(BATTLE, BATTLE_INDEX):
        op.drop_index(BATTLE_INDEX, table_name=BATTLE)
    if _has_foreign_key(BATTLE, BATTLE_FK):
        op.drop_constraint(BATTLE_FK, BATTLE, type_='foreignkey')
    if _has_column(BATTLE, 'question_id'):
        op.drop_column(BATTLE, 'question_id')
    if _has_table(QUESTION):
        op.drop_index('ix_arena_question_arena_challenge_id', table_name=QUESTION)
        op.drop_table(QUESTION)
