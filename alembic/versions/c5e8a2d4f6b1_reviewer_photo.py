"""Reviewer photo: a photo an evaluation manager uploads for a reviewer

Adds the ``reviewer_photo`` table, one row per user who has one. Nobody has
one yet; ``user.picture`` (from Auth0) is unchanged and is not used as a
reviewer photo.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table may already exist; the step checks first.

Revision ID: c5e8a2d4f6b1
Revises: f3b9d1c7e5a2
Create Date: 2026-12-18 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c5e8a2d4f6b1'
down_revision: Union[str, Sequence[str], None] = 'f3b9d1c7e5a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'reviewer_photo'


def _exists() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        TABLE,
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('object_key', sa.String(), nullable=False),
        sa.Column('set_by', sa.String(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('user_id', name='pk_reviewer_photo'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_reviewer_photo_user', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['set_by'], ['user.id'], name='fk_reviewer_photo_set_by', ondelete='SET NULL'),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
