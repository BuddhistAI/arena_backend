"""The Alembic migration that gives each Arena Challenge its own Arena Model
Pool: it adds ``arena_model_pool``, fills it with every enabled Arena Model
for every existing Arena Challenge, and drops ``arena_model.enabled``."""

import datetime
import os
import uuid

import pytest
from sqlalchemy import inspect, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "b5e9d3a7c1f4"
TABLE = "arena_model_pool"

ADMIN = "auth0|admin"
TO_ENGLISH = uuid.UUID("5d1c1e4a-8a63-4a4e-9a51-2f0d7b0c6a10")
TO_CHINESE = uuid.UUID("7e2d2f5b-9b74-4b5f-8b62-3a1e8c1d7b21")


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


def _arena_model_columns():
    import database

    return {column["name"] for column in inspect(database.engine).get_columns("arena_model")}


def _fill(conn):
    """Two Arena Challenges and three Arena Models, one of them disabled, as
    they were before the migration."""
    conn.execute(
        text(
            "INSERT INTO \"user\" (id, username, email, role, created_at, updated_at) "
            "VALUES (:id, 'admin', 'admin@example.org', 'admin', now(), now())"
        ),
        {"id": ADMIN},
    )
    for arena_challenge_id, name, created_at in (
        (TO_ENGLISH, "Tibetan to English", datetime.datetime(2026, 12, 1, 9, 0)),
        (TO_CHINESE, "Tibetan to Chinese", datetime.datetime(2026, 12, 5, 9, 0)),
    ):
        conn.execute(
            text(
                "INSERT INTO arena_challenge (id, name, source_language, target_language, prompt, status, "
                "created_by, created_at) VALUES (:id, :name, 'bo', 'en', 'Translate.', 'live', :user, :at)"
            ),
            {"id": arena_challenge_id, "name": name, "user": ADMIN, "at": created_at},
        )
    for model_id, enabled, created_at in (
        ("openai/gpt-5", True, datetime.datetime(2026, 11, 20, 9, 0)),
        ("anthropic/claude-sonnet-4.5", True, datetime.datetime(2026, 12, 3, 9, 0)),
        ("google/gemini-3-pro", False, datetime.datetime(2026, 11, 20, 9, 0)),
    ):
        conn.execute(
            text(
                "INSERT INTO arena_model (id, display_name, enabled, added_by, created_at, updated_at) "
                "VALUES (:id, :id, :enabled, :user, :at, :at)"
            ),
            {"id": model_id, "enabled": enabled, "user": ADMIN, "at": created_at},
        )


def test_downgrade_drops_the_pools_and_brings_back_the_enabled_flag(before_the_migration):
    assert TABLE not in _tables()
    assert "enabled" in _arena_model_columns()


def test_upgrade_puts_every_enabled_arena_model_in_every_arena_challenges_pool(before_the_migration, alembic_cfg):
    from alembic import command

    import database

    with database.engine.begin() as conn:
        _fill(conn)

    command.upgrade(alembic_cfg, REVISION)

    with database.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT arena_challenge_id, arena_model_id, added_by, added_at FROM arena_model_pool "
                "ORDER BY arena_challenge_id, arena_model_id"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (TO_ENGLISH, "anthropic/claude-sonnet-4.5", ADMIN, datetime.datetime(2026, 12, 3, 9, 0)),
        (TO_ENGLISH, "openai/gpt-5", ADMIN, datetime.datetime(2026, 12, 1, 9, 0)),
        (TO_CHINESE, "anthropic/claude-sonnet-4.5", ADMIN, datetime.datetime(2026, 12, 5, 9, 0)),
        (TO_CHINESE, "openai/gpt-5", ADMIN, datetime.datetime(2026, 12, 5, 9, 0)),
    ]
    assert "enabled" not in _arena_model_columns()
    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM arena_model")).scalar() == 3


def test_upgrade_makes_the_tables_as_the_models_describe_them(before_the_migration, alembic_cfg):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, "head")

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if f"'{TABLE}'" in repr(d) or "'arena_model'" in repr(d)] == []


def test_downgrade_enables_exactly_the_arena_models_in_some_pool(before_the_migration, alembic_cfg):
    from alembic import command

    import database

    with database.engine.begin() as conn:
        _fill(conn)
    command.upgrade(alembic_cfg, REVISION)
    with database.engine.begin() as conn:
        conn.execute(
            text("DELETE FROM arena_model_pool WHERE arena_model_id = 'anthropic/claude-sonnet-4.5'")
        )

    command.downgrade(alembic_cfg, _previous_revision(alembic_cfg))

    with database.engine.connect() as conn:
        enabled = conn.execute(text("SELECT id, enabled FROM arena_model ORDER BY id")).all()
    assert [tuple(row) for row in enabled] == [
        ("anthropic/claude-sonnet-4.5", False),
        ("google/gemini-3-pro", False),
        ("openai/gpt-5", True),
    ]


def test_upgrade_leaves_a_table_create_all_already_made(app, alembic_cfg):
    """The app runs create_all at import, so it may have made the table (and
    an ``arena_model`` without ``enabled``) before the migration runs."""
    from alembic import command

    command.stamp(alembic_cfg, _previous_revision(alembic_cfg))

    command.upgrade(alembic_cfg, REVISION)

    assert TABLE in _tables()
    command.upgrade(alembic_cfg, "head")
