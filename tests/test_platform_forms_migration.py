"""The Alembic migration that adds the tables of the three community forms."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "b5e2c8d4a7f1"
TABLES = {"platform_mistake_report", "platform_help_request", "platform_gift"}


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
    command.stamp(alembic_cfg, "a3d9f1c7e5b2")
    command.upgrade(alembic_cfg, REVISION)
    assert TABLES <= _tables()
