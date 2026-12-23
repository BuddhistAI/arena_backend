"""The Alembic migration that adds collections of official skills."""

import os

import pytest
from sqlalchemy import inspect, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "d8b2f6a4c1e7"


@pytest.fixture
def alembic_cfg(app):
    from alembic.config import Config

    return Config(os.path.join(ROOT, "alembic.ini"))


@pytest.fixture
def before_the_migration(app, alembic_cfg):
    from alembic import command
    from alembic.script import ScriptDirectory

    previous = ScriptDirectory.from_config(alembic_cfg).get_revision(REVISION).down_revision
    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, previous)
    yield
    command.upgrade(alembic_cfg, "head")


def test_saved_skills_stay_and_are_in_no_collection(before_the_migration, alembic_cfg, make_user):
    from alembic import command

    import database

    inspector = inspect(database.engine)
    assert not inspector.has_table("skill_collection")
    assert "collection_id" not in {c["name"] for c in inspector.get_columns("skill_package_version")}
    owner = make_user("admin")
    with database.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO skill_package_version (id, name, owner_id, shared, official, created_at, digest, provenance,"
            " manifest, storage_key, context_bytes) VALUES ('kept', 'glossary', :owner, true, true, now(), 'd', '{}', '[]', 'k', 1)"),
            {"owner": owner.id})

    command.upgrade(alembic_cfg, REVISION)

    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT id, collection_id FROM skill_package_version")).all() == [("kept", None)]


def test_upgrade_matches_the_models_and_may_run_twice(before_the_migration, alembic_cfg):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, REVISION)
    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if "collection" in repr(d)] == []

    # The app's create_all may have made everything before the migration ran.
    command.stamp(alembic_cfg, "c3f7a9e1d5b2")
    command.upgrade(alembic_cfg, REVISION)
