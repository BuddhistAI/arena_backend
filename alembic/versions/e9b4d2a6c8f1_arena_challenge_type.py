"""Arena Challenge type: translation or question answering

Every Arena Challenge gets a ``type``: ``translation`` (what every Arena
Challenge so far is, so existing rows get it) or ``question_answer`` (users
type questions and the models answer them). Like the Arena Prompt and the
languages, it never changes after creation (ADR 0002).

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column and its check may already exist; each step
checks first.

Revision ID: e9b4d2a6c8f1
Revises: b5e9d3a7c1f4
Create Date: 2026-12-11 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e9b4d2a6c8f1'
down_revision: Union[str, Sequence[str], None] = 'b5e9d3a7c1f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'arena_challenge'
CHECK = 'ck_arena_challenge_type'


def _has_type() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns(TABLE)
    return any(column['name'] == 'type' for column in columns)


def _has_check() -> bool:
    checks = sa.inspect(op.get_bind()).get_check_constraints(TABLE)
    return any(check['name'] == CHECK for check in checks)


def upgrade() -> None:
    if not _has_type():
        op.add_column(
            TABLE, sa.Column('type', sa.String(), nullable=False, server_default='translation')
        )
    if not _has_check():
        op.create_check_constraint(CHECK, TABLE, "type IN ('translation', 'question_answer')")


def downgrade() -> None:
    if _has_check():
        op.drop_constraint(CHECK, TABLE, type_='check')
    if _has_type():
        op.drop_column(TABLE, 'type')
