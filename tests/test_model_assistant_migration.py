"""The Alembic migration that adds ``platform_evaluation.source_keys`` and
``model_assistant_usage``."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "f1b7d3a9c5e2"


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


def _inspect():
    import database

    return inspect(database.engine)


def test_this_migration_is_on_the_single_line_of_revisions(alembic_cfg):
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_cfg)
    assert len(script.get_heads()) == 1
    assert REVISION in {rev.revision for rev in script.walk_revisions()}


def test_downgrade_removes_the_column_and_table_and_upgrade_restores_them(before_the_migration, alembic_cfg):
    from alembic import command

    assert "source_keys" not in {c["name"] for c in _inspect().get_columns("platform_evaluation")}
    assert "model_assistant_usage" not in _inspect().get_table_names()
    command.upgrade(alembic_cfg, REVISION)
    assert "source_keys" in {c["name"] for c in _inspect().get_columns("platform_evaluation")}
    assert {c["name"] for c in _inspect().get_columns("model_assistant_usage")} == {"user_id", "day", "messages", "cost_usd"}
    # Running it again over the columns create_all already made changes nothing.
    command.stamp(alembic_cfg, "e7c3a9f5b1d8")
    command.upgrade(alembic_cfg, REVISION)
