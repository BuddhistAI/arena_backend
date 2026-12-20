"""The Alembic migration that adds ``arena_challenge.scripts_enabled`` and
``battle.script_runs``: existing Arena Challenges run no scripts."""

import os

import pytest
from sqlalchemy import inspect, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "f4a7c2e9b6d1"


def _has(table, column):
    import database

    return column in {c["name"] for c in inspect(database.engine).get_columns(table)}


@pytest.fixture
def before_the_migration(app):
    """The test database just before this migration; back at head afterwards."""
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    command.stamp(cfg, "head")
    command.downgrade(cfg, ScriptDirectory.from_config(cfg).get_revision(REVISION).down_revision)
    yield cfg
    command.upgrade(cfg, "head")


def test_existing_arena_challenges_run_no_scripts(before_the_migration):
    import database
    from alembic import command

    assert not _has("arena_challenge", "scripts_enabled") and not _has("battle", "script_runs")
    with database.engine.begin() as conn:
        # SQL, not the model: the user model has columns that later
        # migrations add (web_search).
        conn.execute(
            text(
                "INSERT INTO \"user\" (id, username, email, role, created_at, updated_at) "
                "VALUES ('auth0|admin', 'admin', 'admin@example.org', 'admin', now(), now())"
            )
        )
        conn.execute(
            text(
                "INSERT INTO arena_challenge (id, name, source_language, target_language, prompt, status, "
                "created_by, created_at) VALUES (gen_random_uuid(), 'Old', 'bo', 'en', 'Translate.', 'live', "
                ":admin, now())"
            ),
            {"admin": "auth0|admin"},
        )

    command.upgrade(before_the_migration, REVISION)

    assert _has("battle", "script_runs")
    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT scripts_enabled FROM arena_challenge")).scalars().all() == [False]
