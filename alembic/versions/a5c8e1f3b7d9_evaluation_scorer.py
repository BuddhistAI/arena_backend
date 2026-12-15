"""Keep the Scorer chosen for a draft evaluation until its benchmark is attached."""

import sqlalchemy as sa
from alembic import op

revision = "a5c8e1f3b7d9"
down_revision = "e4d07b422ab3"


def upgrade():
    # Some deployments adopted Base.metadata.create_all before stamping Alembic.
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if inspector is None or "scorer" not in {
        column["name"] for column in inspector.get_columns("platform_evaluation")
    }:
        op.add_column("platform_evaluation", sa.Column("scorer", sa.JSON))


def downgrade():
    op.drop_column("platform_evaluation", "scorer")
