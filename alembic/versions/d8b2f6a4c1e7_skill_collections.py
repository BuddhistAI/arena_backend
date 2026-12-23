"""Collections of official skills

Adds ``skill_collection`` (a name in each UI language) and
``skill_package_version.collection_id``. Every existing skill stays as it was:
in no collection.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the table and column may already exist; each step checks
first.

Revision ID: d8b2f6a4c1e7
Revises: c3f7a9e1d5b2
Create Date: 2026-12-23 21:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd8b2f6a4c1e7'
down_revision: Union[str, Sequence[str], None] = 'c3f7a9e1d5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = 'ix_skill_package_version_collection_id'


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return 'collection_id' in {c['name'] for c in inspector.get_columns('skill_package_version')}


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('skill_collection'):
        op.create_table(
            'skill_collection',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('names', sa.JSON(), nullable=False),
            sa.Column('created_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
        )
    if not _has_column():
        op.add_column(
            'skill_package_version',
            sa.Column('collection_id', sa.String(), sa.ForeignKey('skill_collection.id', ondelete='SET NULL'), nullable=True),
        )
        op.create_index(INDEX, 'skill_package_version', ['collection_id'])


def downgrade() -> None:
    if _has_column():
        op.drop_index(INDEX, table_name='skill_package_version')
        op.drop_column('skill_package_version', 'collection_id')
    op.execute('DROP TABLE IF EXISTS skill_collection')
