"""Point the three curated BuddhistAI guides at the canonical Docs.

Only update matching existing URLs; retain administrator edits, IDs, statuses
and all unrelated resource entries. New databases receive the same links from
the initial resource seed.
"""
from alembic import op
import sqlalchemy as sa

revision = "d6a2c4e8b1f0"
down_revision = "c4e8a1f7b2d9"
branch_labels = None
depends_on = None

LINKS = (
    ("buddhistai-learn", "https://buddhistai.github.io/knowledge-base/learn/", "https://buddhistai.org/docs?article=learn%2FREADME.md#reference"),
    ("buddhistai-directory", "https://buddhistai.github.io/knowledge-base/directory/", "https://buddhistai.org/docs?article=directory%2FREADME.md#reference"),
    ("buddhistai-gepa", "https://buddhistai.github.io/knowledge-base/learn/improve-your-skill-with-gepa.html", "https://buddhistai.org/docs?article=learn%2Fimprove-your-skill-with-gepa.md#reference"),
)
TABLE = sa.table("platform_resource_suggestion", sa.column("slug", sa.String()), sa.column("url", sa.Text()))


def upgrade():
    for slug, old, new in LINKS:
        op.execute(TABLE.update().where(TABLE.c.slug == slug, TABLE.c.url == old).values(url=new))


def downgrade():
    for slug, old, new in LINKS:
        op.execute(TABLE.update().where(TABLE.c.slug == slug, TABLE.c.url == new).values(url=old))
