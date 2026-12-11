"""Challenge dataset_key: the Dataset zip participants download

Every Challenge gets one public zip with its Inputs, sample Predictions File,
README and media. Existing Challenges start with none; run
``scripts/build_challenge_datasets.py`` after upgrading to build theirs.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column may already exist; each step checks first.

Revision ID: c7e1a9d3f5b2
Revises: b5e9d3a7c1f4
Create Date: 2026-12-11 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c7e1a9d3f5b2'
down_revision: Union[str, Sequence[str], None] = 'b5e9d3a7c1f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_dataset_key() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns('challenge')
    return any(column['name'] == 'dataset_key' for column in columns)


def upgrade() -> None:
    if not _has_dataset_key():
        op.add_column('challenge', sa.Column('dataset_key', sa.String(), nullable=True))


def downgrade() -> None:
    if _has_dataset_key():
        op.drop_column('challenge', 'dataset_key')
