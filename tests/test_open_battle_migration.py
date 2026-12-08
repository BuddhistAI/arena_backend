"""The Alembic migration that adds the partial unique index allowing each
user one Open Battle."""

import os

import pytest
from sqlalchemy import inspect

from models.battle import OPEN_BATTLE_PER_USER_INDEX

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "e2a7c5f9b3d1"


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


def _inspect():
    import database

    return inspect(database.engine)


def _open_battle_index():
    indexes = {index["name"]: index for index in _inspect().get_indexes("battle")}
    return indexes.get(OPEN_BATTLE_PER_USER_INDEX)


def test_downgrade_drops_the_index_and_keeps_the_battle_table(before_the_migration):
    assert _open_battle_index() is None
    assert "battle" in _inspect().get_table_names()


def test_upgrade_creates_a_unique_index_on_the_user_for_generating_and_ready_battles(
    before_the_migration, alembic_cfg
):
    from alembic import command

    command.upgrade(alembic_cfg, REVISION)

    index = _open_battle_index()
    assert index is not None
    assert index["unique"]
    assert index["column_names"] == ["user_id"]
    where = index["dialect_options"]["postgresql_where"]
    assert "'generating'" in where and "'ready'" in where
    assert "'voted'" not in where and "'failed'" not in where


def test_upgrade_leaves_an_index_create_all_already_made(app, alembic_cfg):
    """The app runs create_all at import, so it may have made the index before
    the migration runs."""
    from alembic import command

    command.stamp(alembic_cfg, _previous_revision(alembic_cfg))

    command.upgrade(alembic_cfg, REVISION)

    assert _open_battle_index() is not None
    command.upgrade(alembic_cfg, "head")
