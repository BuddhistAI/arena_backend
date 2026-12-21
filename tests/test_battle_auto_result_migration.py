"""The Alembic migration that adds ``battle.auto_result`` and
``battle.finish_reasons``."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "a3d9f1c7e5b2"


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


def _columns():
    import database

    return {c["name"] for c in inspect(database.engine).get_columns("battle")}


def test_this_migration_is_in_the_single_history(alembic_cfg):
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_cfg)
    assert len(script.get_heads()) == 1
    assert REVISION in {rev.revision for rev in script.walk_revisions()}


def test_downgrade_removes_the_columns_and_upgrade_restores_them(before_the_migration, alembic_cfg):
    from alembic import command

    assert {"auto_result", "finish_reasons"}.isdisjoint(_columns())
    command.upgrade(alembic_cfg, REVISION)
    assert {"auto_result", "finish_reasons"} <= _columns()
    # Running it again over the columns create_all already made changes nothing.
    command.stamp(alembic_cfg, "f1b7d3a9c5e2")
    command.upgrade(alembic_cfg, REVISION)
    assert {"auto_result", "finish_reasons"} <= _columns()
