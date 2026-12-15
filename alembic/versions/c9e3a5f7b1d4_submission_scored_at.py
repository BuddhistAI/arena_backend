"""Record genuine scoring completion times without guessing historical dates."""
from alembic import op
import sqlalchemy as sa

revision = "c9e3a5f7b1d4"
down_revision = "b8d2f4a6c0e1"
branch_labels = None
depends_on = None


def _has_column():
    return any(column["name"] == "scored_at" for column in sa.inspect(op.get_bind()).get_columns("submission"))


def upgrade():
    if op.get_context().as_sql or not _has_column():
        op.add_column("submission", sa.Column("scored_at", sa.DateTime(), nullable=True))


def downgrade():
    if op.get_context().as_sql or _has_column():
        op.drop_column("submission", "scored_at")
