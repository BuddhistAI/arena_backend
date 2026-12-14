"""Save opt-in human generation settings without changing historical battles."""
from alembic import op
import sqlalchemy as sa

revision = "b8d2f4a6c0e1"
down_revision = "a7f1b3c5d9e2"
branch_labels = None
depends_on = None


def _has_column():
    return any(column["name"] == "generation_settings" for column in sa.inspect(op.get_bind()).get_columns("battle"))


def upgrade():
    if op.get_context().as_sql or not _has_column():
        op.add_column("battle", sa.Column("generation_settings", sa.JSON(), nullable=True))


def downgrade():
    if op.get_context().as_sql or _has_column():
        op.drop_column("battle", "generation_settings")
