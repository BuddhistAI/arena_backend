"""The Alembic migration that adds the Arena Model table (`arena_model`)."""

import os

import pytest
from sqlalchemy import inspect

PREVIOUS_REVISION = "a8c4e1f6b2d9"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def alembic_cfg(app):
    from alembic import command
    from alembic.config import Config

    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    command.stamp(cfg, "head")
    yield cfg
    command.upgrade(cfg, "head")


def _has_arena_model_table() -> bool:
    import database

    return inspect(database.engine).has_table("arena_model")


def test_downgrading_drops_the_arena_model_table_and_upgrading_restores_it_as_the_model_says(alembic_cfg):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.downgrade(alembic_cfg, PREVIOUS_REVISION)
    assert not _has_arena_model_table()

    command.upgrade(alembic_cfg, "head")

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if "arena_model" in repr(d)] == []


def test_upgrading_keeps_an_arena_model_table_the_app_already_created(alembic_cfg):
    """The app runs create_all when it starts, so the table may exist before
    the migration runs."""
    from alembic import command

    import database
    from models import ArenaModel

    command.downgrade(alembic_cfg, PREVIOUS_REVISION)
    ArenaModel.__table__.create(database.engine)

    command.upgrade(alembic_cfg, "head")

    assert _has_arena_model_table()
