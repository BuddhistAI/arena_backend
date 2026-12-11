"""The Alembic migration that gives each Arena Challenge a ``type``: every
existing Arena Challenge is a translation one, and the column only takes
``translation`` or ``question_answer``."""

import datetime
import os
import uuid

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "e9b4d2a6c8f1"
TABLE = "arena_challenge"

ADMIN = "auth0|admin"
TO_ENGLISH = uuid.UUID("5d1c1e4a-8a63-4a4e-9a51-2f0d7b0c6a10")


@pytest.fixture
def alembic_cfg(app):
    from alembic.config import Config

    return Config(os.path.join(ROOT, "alembic.ini"))


def _previous_revision(alembic_cfg):
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(alembic_cfg).get_revision(REVISION).down_revision


@pytest.fixture
def before_the_migration(app, alembic_cfg):
    """The test database at the revision just before this migration; upgraded
    back to head afterwards."""
    from alembic import command

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, _previous_revision(alembic_cfg))
    yield
    command.upgrade(alembic_cfg, "head")


def _columns():
    import database

    return {column["name"] for column in inspect(database.engine).get_columns(TABLE)}


def _fill(conn):
    """One Arena Challenge as it was before the migration."""
    conn.execute(
        text(
            "INSERT INTO \"user\" (id, username, email, role, created_at, updated_at) "
            "VALUES (:id, 'admin', 'admin@example.org', 'admin', now(), now())"
        ),
        {"id": ADMIN},
    )
    conn.execute(
        text(
            "INSERT INTO arena_challenge (id, name, source_language, target_language, prompt, status, "
            "created_by, created_at) VALUES (:id, 'Tibetan to English', 'bo', 'en', 'Translate.', 'live', "
            ":user, :at)"
        ),
        {"id": TO_ENGLISH, "user": ADMIN, "at": datetime.datetime(2026, 12, 1, 9, 0)},
    )


def test_downgrade_drops_the_type(before_the_migration):
    assert "type" not in _columns()


def test_upgrade_makes_every_existing_arena_challenge_a_translation_one(before_the_migration, alembic_cfg):
    from alembic import command

    import database

    with database.engine.begin() as conn:
        _fill(conn)

    command.upgrade(alembic_cfg, REVISION)

    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT type FROM arena_challenge")).scalars().all() == ["translation"]


def test_upgrade_refuses_an_unknown_type(before_the_migration, alembic_cfg):
    from alembic import command

    import database

    with database.engine.begin() as conn:
        _fill(conn)
    command.upgrade(alembic_cfg, REVISION)

    with pytest.raises(IntegrityError, match="ck_arena_challenge_type"):
        with database.engine.begin() as conn:
            conn.execute(text("UPDATE arena_challenge SET type = 'summary'"))


def test_upgrade_makes_the_table_as_the_model_describes_it(before_the_migration, alembic_cfg):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, "head")

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if f"'{TABLE}'" in repr(d)] == []


def test_upgrade_leaves_a_column_create_all_already_made(app, alembic_cfg):
    """The app runs create_all at import, so the column and its check may
    exist before the migration runs."""
    from alembic import command

    command.stamp(alembic_cfg, _previous_revision(alembic_cfg))

    command.upgrade(alembic_cfg, REVISION)

    assert "type" in _columns()
    command.upgrade(alembic_cfg, "head")
