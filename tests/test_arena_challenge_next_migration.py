"""The Alembic migration that adds the Zero-shot Arena's Arena Challenge table,
under its temporary name ``arena_challenge_next``, while the template Arena's
``arena_challenge`` table stays. The launch migration later renames it to
``arena_challenge`` (``test_zero_shot_arena_launch_migration.py``)."""

import os

import pytest
from sqlalchemy import inspect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "a8c4e1f6b2d9"
TABLE = "arena_challenge_next"
LATER_COLUMNS = {
    "type": "ck_arena_challenge_type",
    "access": "ck_arena_challenge_access",
    "description": None,
    "skill_source": None,
    "scripts_enabled": None,
}
"""Columns (and their checks) later migrations add to the Arena Challenge
table, so the pre-launch table has none of them."""


@pytest.fixture
def alembic_cfg(app):
    from alembic.config import Config

    return Config(os.path.join(ROOT, "alembic.ini"))


@pytest.fixture
def before_the_migration(app, alembic_cfg):
    """The test database at the revision just before this migration; upgraded
    back to head afterwards."""
    from alembic import command
    from alembic.script import ScriptDirectory

    previous = ScriptDirectory.from_config(alembic_cfg).get_revision(REVISION).down_revision
    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, previous)
    yield
    command.upgrade(alembic_cfg, "head")


def _tables():
    import database

    return set(inspect(database.engine).get_table_names())


def pre_launch_arena_challenge_table():
    """The Arena Challenge model's table under its pre-launch name, in a
    metadata of its own (with the user table it refers to), without the
    columns later migrations add."""
    from sqlalchemy import MetaData

    from models import ArenaChallenge, User

    metadata = MetaData()
    User.__table__.to_metadata(metadata)
    table = ArenaChallenge.__table__.to_metadata(metadata, name=TABLE)
    for column_name, check_name in LATER_COLUMNS.items():
        table._columns.remove(table.c[column_name])
        if check_name:
            table.constraints -= {constraint for constraint in table.constraints if constraint.name == check_name}
    return table


def test_downgrade_drops_the_table_and_keeps_the_template_arenas(before_the_migration):
    assert TABLE not in _tables()
    assert "arena_challenge" in _tables()


def test_upgrade_creates_the_table_as_the_model_describes_it(before_the_migration, alembic_cfg):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, REVISION)

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), pre_launch_arena_challenge_table().metadata)
    # Quoted, so a later table's foreign key to it (e.g. battle's) is not a match.
    assert [d for d in diffs if f"'{TABLE}'" in repr(d)] == []
    assert "arena_challenge" in _tables()


def test_upgrade_leaves_a_table_create_all_already_made(before_the_migration, alembic_cfg):
    """Before launch the app ran create_all at import, so it may have made the
    table before the migration ran."""
    from alembic import command

    import database

    pre_launch_arena_challenge_table().create(database.engine)

    command.upgrade(alembic_cfg, REVISION)

    assert TABLE in _tables()
