"""The Alembic migration that adds the gap tables."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "c3f7a9e1d5b2"
TABLES = {"platform_gap", "platform_gap_offer"}


@pytest.fixture
def alembic_cfg(app):
    from alembic.config import Config

    return Config(os.path.join(ROOT, "alembic.ini"))


@pytest.fixture
def before_the_migration(app, alembic_cfg):
    """The test database just before this migration; back at head afterwards."""
    from alembic import command
    from alembic.script import ScriptDirectory

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, ScriptDirectory.from_config(alembic_cfg).get_revision(REVISION).down_revision)
    yield
    command.upgrade(alembic_cfg, "head")


def _tables():
    import database

    return set(inspect(database.engine).get_table_names())


def test_this_migration_is_in_the_single_history(alembic_cfg):
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_cfg)
    assert len(script.get_heads()) == 1
    assert REVISION in {rev.revision for rev in script.walk_revisions()}


def test_downgrade_removes_the_tables_and_upgrade_restores_them(before_the_migration, alembic_cfg):
    from alembic import command

    assert TABLES.isdisjoint(_tables())
    command.upgrade(alembic_cfg, REVISION)
    assert TABLES <= _tables()
    # Running it again over the tables create_all already made changes nothing.
    command.stamp(alembic_cfg, "b8e4f2a6c9d1")
    command.upgrade(alembic_cfg, REVISION)
    assert TABLES <= _tables()
