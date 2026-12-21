"""Official skills that admins upload in Administration

Adds ``skill_package_version.official``. An official skill is listed first in
the skill pickers, and admins may hide it from other users and show it again.
Every existing skill stays as it was: not official.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the column may already exist; each step checks first.

Revision ID: c6f1a8e3d2b9
Revises: b5e2c8d4a7f1
Create Date: 2026-12-21 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c6f1a8e3d2b9'
down_revision: Union[str, Sequence[str], None] = 'b5e2c8d4a7f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(table) and column in {c['name'] for c in inspector.get_columns(table)}


def upgrade() -> None:
    if not _has_column('skill_package_version', 'official'):
        op.add_column(
            'skill_package_version',
            sa.Column('official', sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    if _has_column('skill_package_version', 'official'):
        op.drop_column('skill_package_version', 'official')
