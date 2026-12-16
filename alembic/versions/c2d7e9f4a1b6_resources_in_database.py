"""Keep the whole resource directory in the database, editable by admins.

The entries that were read from a JSON file join the community suggestions in
``platform_resource_suggestion``. ``slug`` keeps their readable public ids, so
shared links still work. The guards support create_all installations, as earlier
migrations do.
"""
from alembic import op
import sqlalchemy as sa

from service.resource_seed import seed

revision = "c2d7e9f4a1b6"
down_revision = "b8fa61ce37a2"
branch_labels = None
depends_on = None

TABLE = "platform_resource_suggestion"


def _status_check(values):
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_platform_resource_status")
    op.create_check_constraint("ck_platform_resource_status", TABLE, f"status IN ({values})")


def upgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Importing the resource directory requires an online connection.")
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if "slug" not in existing:
        op.add_column(TABLE, sa.Column("slug", sa.String(120), nullable=True))
        op.create_unique_constraint("uq_platform_resource_slug", TABLE, ["slug"])
    if "links" not in existing:
        op.add_column(TABLE, sa.Column("links", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
    if "source" not in existing:
        op.add_column(TABLE, sa.Column("source", sa.String(120), nullable=True))
    if "updated_by" not in existing:
        op.add_column(TABLE, sa.Column("updated_by", sa.String(), sa.ForeignKey("user.id"), nullable=True))
    if "updated_at" not in existing:
        op.add_column(TABLE, sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.alter_column(TABLE, "user_id", existing_type=sa.String(), nullable=True)
    _status_check("'pending','accepted','rejected','archived'")
    seed(op.get_bind())


def downgrade():
    # The previous version reads curated entries from its own file and only
    # knows community rows, so entries added or edited by admins are lost here.
    op.execute(f"DELETE FROM {TABLE} WHERE source IS NOT NULL")
    op.execute(f"UPDATE {TABLE} SET status = 'rejected' WHERE status = 'archived'")
    _status_check("'pending','accepted','rejected'")
    op.alter_column(TABLE, "user_id", existing_type=sa.String(), nullable=False)
    op.drop_constraint("uq_platform_resource_slug", TABLE, type_="unique")
    for column in ("updated_at", "updated_by", "source", "links", "slug"):
        op.drop_column(TABLE, column)
