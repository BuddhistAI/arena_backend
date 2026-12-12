"""Arena Evaluators: who may battle in an Arena Challenge

Every Arena Challenge gets an ``access``: ``open`` (anyone signed in may
start Battles, as every Arena Challenge so far, so existing rows get it) or
``evaluators`` (only the users in ``arena_challenge_evaluator``, and
admins). The new table lists each Arena Challenge's Arena Evaluators.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column, its check and the table may already exist;
each step checks first.

Revision ID: f2d6b8a4c1e7
Revises: e9b4d2a6c8f1
Create Date: 2026-12-12 13:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f2d6b8a4c1e7'
down_revision: Union[str, Sequence[str], None] = 'e9b4d2a6c8f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'arena_challenge'
CHECK = 'ck_arena_challenge_access'
EVALUATORS = 'arena_challenge_evaluator'


def _inspector():
    return sa.inspect(op.get_bind())


def _has_access() -> bool:
    return any(column['name'] == 'access' for column in _inspector().get_columns(TABLE))


def _has_check() -> bool:
    return any(check['name'] == CHECK for check in _inspector().get_check_constraints(TABLE))


def _has_evaluators() -> bool:
    return _inspector().has_table(EVALUATORS)


def upgrade() -> None:
    if not _has_access():
        op.add_column(TABLE, sa.Column('access', sa.String(), nullable=False, server_default='open'))
    if not _has_check():
        op.create_check_constraint(CHECK, TABLE, "access IN ('open', 'evaluators')")
    if not _has_evaluators():
        op.create_table(
            EVALUATORS,
            sa.Column('arena_challenge_id', postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('added_by', sa.String(), nullable=False),
            sa.Column('added_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ['arena_challenge_id'],
                ['arena_challenge.id'],
                name='fk_arena_challenge_evaluator_arena_challenge',
                ondelete='CASCADE',
            ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_arena_challenge_evaluator_user'),
            sa.ForeignKeyConstraint(['added_by'], ['user.id'], name='fk_arena_challenge_evaluator_added_by'),
            sa.PrimaryKeyConstraint('arena_challenge_id', 'user_id', name='pk_arena_challenge_evaluator'),
        )
        op.create_index('ix_arena_challenge_evaluator_user_id', EVALUATORS, ['user_id'])


def downgrade() -> None:
    if _has_evaluators():
        op.drop_index('ix_arena_challenge_evaluator_user_id', table_name=EVALUATORS)
        op.drop_table(EVALUATORS)
    if _has_check():
        op.drop_constraint(CHECK, TABLE, type_='check')
    if _has_access():
        op.drop_column(TABLE, 'access')
