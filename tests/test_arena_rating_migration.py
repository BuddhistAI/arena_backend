"""The Alembic migration that adds the Zero-shot Arena's Rating table."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "d8b2e6f4a1c7"
TABLE = "arena_rating"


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


def _tables():
    import database

    return set(inspect(database.engine).get_table_names())


def test_downgrade_drops_the_rating_table_only(before_the_migration):
    assert TABLE not in _tables()
    assert {"arena_challenge_next", "arena_model", "battle"} <= _tables()


def test_upgrade_creates_the_table_as_the_model_describes_it(before_the_migration, alembic_cfg):
    """Compared at head: the model describes the table after the launch
    migration renamed the Arena Challenge table its foreign key points at."""
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, "head")

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if f"'{TABLE}'" in repr(d)] == []


def test_upgrade_leaves_a_table_create_all_already_made(app, alembic_cfg):
    """The app runs create_all at import, so it may have made the table before
    the migration runs."""
    from alembic import command

    command.stamp(alembic_cfg, _previous_revision(alembic_cfg))

    command.upgrade(alembic_cfg, REVISION)

    assert TABLE in _tables()
    command.upgrade(alembic_cfg, "head")
