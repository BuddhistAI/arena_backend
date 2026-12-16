"""Add private AI profiles and owner-reviewed translation comparisons."""
from alembic import op
import sqlalchemy as sa

revision = "b8fa61ce37a2"
down_revision = "a5c8e1f3b7d9"


def upgrade():
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, fields in (
        ("platform_personal_ai", [("name", sa.String), ("base_model", sa.String), ("notes", sa.String)]),
        ("platform_private_comparison", [("created_at", sa.DateTime), ("setup", sa.JSON), ("passages", sa.JSON)]),
    ):
        if inspector is None or not inspector.has_table(table):
            op.create_table(
                table, sa.Column("id", sa.String, primary_key=True),
                sa.Column("owner_id", sa.String, sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
                *(sa.Column(name, kind, nullable=False) for name, kind in fields),
            )
            op.create_index("ix_" + table + "_owner_id", table, ["owner_id"])


def downgrade():
    op.drop_table("platform_private_comparison")
    op.drop_table("platform_personal_ai")
