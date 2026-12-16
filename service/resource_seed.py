"""The directory entries a new or upgraded database starts with.

``initial_resources.json`` is a one-time import, not the live directory: admins
manage entries in the database (``service.platform_community``). Changing the
file does not change an existing installation. Only the migration and the
empty-database bootstrap call ``seed``. It adds entries whose ``slug`` is
missing and never touches one that is there, edited or archived.
"""
import datetime
import json
import uuid
from pathlib import Path

import sqlalchemy as sa

INITIAL = json.loads((Path(__file__).parent / "data" / "initial_resources.json").read_text())
CURATED_SOURCE = "Curated directory"

# Its own table description, so a later model change cannot alter the migration.
TABLE = sa.table(
    "platform_resource_suggestion",
    sa.column("id", sa.Uuid(as_uuid=True)), sa.column("slug", sa.String), sa.column("name", sa.String),
    sa.column("url", sa.Text), sa.column("category", sa.String), sa.column("description", sa.Text),
    sa.column("languages", sa.JSON), sa.column("tags", sa.JSON), sa.column("links", sa.JSON),
    sa.column("license", sa.String), sa.column("workflow", sa.JSON), sa.column("source", sa.String),
    sa.column("status", sa.String), sa.column("created_at", sa.DateTime),
)


def seed(connection):
    """Insert the missing initial entries; returns how many were added."""
    present = set(connection.execute(sa.select(TABLE.c.slug).where(TABLE.c.slug.is_not(None))).scalars())
    created_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    rows = [
        dict(id=uuid.uuid4(), slug=entry["id"], name=entry["name"], url=entry["url"], category=entry["category"],
             description=entry["description"], languages=entry["languages"], tags=entry["tags"], links=entry["links"],
             license=entry["license"], workflow=entry.get("workflow"), source=entry.get("source", CURATED_SOURCE),
             status="accepted", created_at=created_at)
        for entry in INITIAL if entry["id"] not in present
    ]
    if rows:
        connection.execute(sa.insert(TABLE), rows)
    return len(rows)
