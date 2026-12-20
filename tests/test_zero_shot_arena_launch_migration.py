"""The launch migration: the template Arena's tables go and the Zero-shot
Arena's Arena Challenge table takes its final name (ADR 0003).

Like the Challenge migration test, it takes the test database to the revision
before launch, fills it with template Arena rows next to an Arena Challenge
with a Battle and a Rating and a Challenge with its category, user and model,
upgrades, and checks what is left.
"""

import datetime
import os
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVISION = "f4c8e2a6d0b3"

TEMPLATE_ARENA_TABLES = {
    "arena_challenge",
    "template_v2",
    "battle_result",
    "elo_rating_by_template",
    "elo_rating_by_model",
    "elo_rating_by_model_and_template",
    "text_category",
    "model_version",
    "translation_job",
    "translation_output",
    "vote",
}
# Every template Arena table but arena_challenge, whose name the Arena Challenge
# takes over.
GONE_TABLES = TEMPLATE_ARENA_TABLES - {"arena_challenge"}
CHALLENGE_TABLES = ["user", "category", "model", "challenge"]

ARENA_CHALLENGE_ID = uuid.UUID("5d1c1e4a-8a63-4a4e-9a51-2f0d7b0c6a10")
BATTLE_ID = uuid.UUID("9b0f7a52-3a0c-4c3e-8f0a-6a5d7e1b2c34")
NOW = datetime.datetime(2026, 12, 8, 12, 0)


@pytest.fixture
def alembic_cfg(app):
    from alembic.config import Config

    return Config(os.path.join(ROOT, "alembic.ini"))


def _previous_revision(alembic_cfg):
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(alembic_cfg).get_revision(REVISION).down_revision


def _fill_the_template_arena(conn, user_id):
    conn.execute(text("INSERT INTO text_category (id, name, created_at, updated_at) VALUES ('tc', 'Sutra', 'x', 'x')"))
    conn.execute(
        text(
            "INSERT INTO arena_challenge (id, text_category_id, user_id, challenge_name, from_language, "
            "to_language, created_at, updated_at) VALUES ('old', 'tc', :user, 'Translate the Heart Sutra', "
            "'bo', 'en', now(), now())"
        ),
        {"user": user_id},
    )
    conn.execute(
        text(
            "INSERT INTO template_v2 (id, template_name, user_id, template, challenge_id, created_at, "
            "updated_at) VALUES ('t', 'Literal', :user, '{input}', 'old', now(), now())"
        ),
        {"user": user_id},
    )
    conn.execute(
        text(
            "INSERT INTO battle_result (id, \"template_A_id\", \"template_B_id\", \"model_A\", \"model_B\", "
            "voter_user_id, challenge_id, winner_status, created_at, updated_at) "
            "VALUES ('br', 't', 't', 'gpt-4o', 'claude', :user, 'old', 'a', now(), now())"
        ),
        {"user": user_id},
    )
    conn.execute(
        text(
            "INSERT INTO elo_rating_by_template (id, template_id, challenge_id, elo_rating, created_at, "
            "updated_at) VALUES ('e1', 't', 'old', 1016, now(), now())"
        )
    )
    conn.execute(
        text(
            "INSERT INTO elo_rating_by_model (id, model_name, challenge_id, elo_rating, created_at, "
            "updated_at) VALUES ('e2', 'gpt-4o', 'old', 1016, now(), now())"
        )
    )
    conn.execute(
        text(
            "INSERT INTO elo_rating_by_model_and_template (id, model_name, template_id, challenge_id, "
            "elo_rating, created_at, updated_at) VALUES ('e3', 'gpt-4o', 't', 'old', 1016, now(), now())"
        )
    )
    version, job, output_a, output_b = (uuid.UUID(int=n) for n in (1, 2, 3, 4))
    conn.execute(
        text("INSERT INTO model_version (id, version, provider, vote_count, created_at) VALUES (:id, 'gpt-4o', 'openai', 1, now())"),
        {"id": version},
    )
    conn.execute(
        text("INSERT INTO translation_job (id, source_text, user_id, created_at) VALUES (:id, 'om', :user, now())"),
        {"id": job, "user": user_id},
    )
    for output in (output_a, output_b):
        conn.execute(
            text(
                "INSERT INTO translation_output (id, job_id, model_version_id, streamed_text, created_at) "
                "VALUES (:id, :job, :version, 'om', now())"
            ),
            {"id": output, "job": job, "version": version},
        )
    conn.execute(
        text(
            "INSERT INTO vote (id, user_id, translation_job_id, translation_output_a_id, "
            "translation_output_b_id, winner_id, is_tie, created_at, updated_at) "
            "VALUES (:id, :user, :job, :a, :b, :a, 0, now(), now())"
        ),
        {"id": uuid.uuid4(), "user": user_id, "job": job, "a": output_a, "b": output_b},
    )


def _fill_the_zero_shot_arena(conn, user_id):
    for model_id, name in (("openai/gpt-5", "GPT-5"), ("anthropic/claude-sonnet-4.5", "Claude Sonnet 4.5")):
        conn.execute(
            text(
                "INSERT INTO arena_model (id, display_name, enabled, added_by, created_at, updated_at) "
                "VALUES (:id, :name, true, :user, :now, :now)"
            ),
            {"id": model_id, "name": name, "user": user_id, "now": NOW},
        )
    conn.execute(
        text(
            "INSERT INTO arena_challenge_next (id, name, source_language, target_language, prompt, status, "
            "created_by, created_at) VALUES (:id, 'Tibetan to English', 'bo', 'en', "
            "'Translate the Tibetan text into English.', 'live', :user, :now)"
        ),
        {"id": ARENA_CHALLENGE_ID, "user": user_id, "now": NOW},
    )
    conn.execute(
        text(
            "INSERT INTO battle (id, arena_challenge_id, user_id, input_text, model_a, model_b, output_a, "
            "output_b, status, result, created_at, voted_at) VALUES (:id, :challenge, :user, 'om mani padme hum', "
            "'openai/gpt-5', 'anthropic/claude-sonnet-4.5', 'A', 'B', 'voted', 'a', :now, :now)"
        ),
        {"id": BATTLE_ID, "challenge": ARENA_CHALLENGE_ID, "user": user_id, "now": NOW},
    )
    for model_id, rating in (("openai/gpt-5", 1016.0), ("anthropic/claude-sonnet-4.5", 1000.0)):
        conn.execute(
            text(
                "INSERT INTO arena_rating (arena_challenge_id, arena_model_id, rating, vote_count, updated_at) "
                "VALUES (:challenge, :model, :rating, 1, :now)"
            ),
            {"challenge": ARENA_CHALLENGE_ID, "model": model_id, "rating": rating, "now": NOW},
        )


@pytest.fixture
def before_launch(app, db, alembic_cfg):
    """The test database at the revision before launch, holding the template
    Arena's rows, an Arena Challenge with a Battle and Ratings, and a Challenge
    with its user, category and model. Upgraded back to head afterwards."""
    from alembic import command

    import database
    from models import Category, Model

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, _previous_revision(alembic_cfg))
    try:
        # SQL, not the model: the model has columns that later migrations add
        # (web_search), which the table at this revision does not have yet.
        db.execute(
            text(
                "INSERT INTO \"user\" (id, username, email, role, created_at, updated_at) "
                "VALUES (:id, :username, :email, 'admin', now(), now())"
            ),
            {"id": "auth0|admin", "username": "admin", "email": "admin@example.org"},
        )
        user = SimpleNamespace(id="auth0|admin")
        category = Category(name="OCR", created_by=user.id, updated_by=user.id)
        model = Model(name="ocr-model", created_by=user.id, updated_by=user.id)
        db.add_all([category, model])
        db.flush()
        # SQL, not the model: the model has columns that later migrations add
        # (dataset_key), which the table at this revision does not have yet.
        db.execute(
            text(
                "INSERT INTO challenge (id, title, category_id, created_by, scorer_name, scorer_params, "
                "direction, scorer_label, package_version, inputs_key, ground_truth_key, repo_name, "
                "created_at, updated_at) VALUES (:id, 'Tibetan OCR', :category, :user, 'cer', '{}', "
                "'lower_is_better', 'Character Error Rate', '0.3.0', 'inputs.jsonl', 'ground_truth.jsonl', "
                "'challenge-tibetan-ocr', now(), now())"
            ),
            {"id": uuid.uuid4(), "category": category.id, "user": user.id},
        )
        db.commit()
        with database.engine.begin() as conn:
            _fill_the_template_arena(conn, user.id)
            _fill_the_zero_shot_arena(conn, user.id)
        # Reading user.id above began a transaction holding locks that would
        # block the migration's DDL.
        db.rollback()
        yield
    finally:
        db.rollback()
        command.upgrade(alembic_cfg, "head")


def _tables():
    import database

    return set(inspect(database.engine).get_table_names())


def _rows(sql, **params):
    import database

    with database.engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _count(table):
    return _rows(f'SELECT count(*) FROM "{table}"')[0][0]


def _upgrade(alembic_cfg):
    from alembic import command

    command.upgrade(alembic_cfg, REVISION)


def test_launch_drops_the_template_arenas_tables(before_launch, alembic_cfg):
    import database

    _upgrade(alembic_cfg)

    tables = _tables()
    assert GONE_TABLES & tables == set()
    assert "arena_challenge_next" not in tables
    columns = {c["name"] for c in inspect(database.engine).get_columns("arena_challenge")}
    assert "challenge_name" not in columns
    assert {"name", "source_language", "target_language", "prompt", "status"} <= columns


def test_launch_keeps_the_arena_challenge_under_its_final_name_with_its_battles_and_ratings(
    before_launch, alembic_cfg
):
    _upgrade(alembic_cfg)

    assert _rows("SELECT id, name, status FROM arena_challenge") == [
        (ARENA_CHALLENGE_ID, "Tibetan to English", "live")
    ]
    assert _rows(
        "SELECT b.id, b.result FROM battle b JOIN arena_challenge c ON c.id = b.arena_challenge_id"
    ) == [(BATTLE_ID, "a")]
    assert sorted(_rows("SELECT arena_model_id, rating FROM arena_rating WHERE arena_challenge_id = :id", id=ARENA_CHALLENGE_ID)) == [
        ("anthropic/claude-sonnet-4.5", 1000.0),
        ("openai/gpt-5", 1016.0),
    ]


def test_after_launch_battles_and_ratings_still_point_at_the_arena_challenge(before_launch, alembic_cfg):
    import database

    _upgrade(alembic_cfg)

    referred = {
        (table, fk["name"]): fk["referred_table"]
        for table in ("battle", "arena_rating")
        for fk in inspect(database.engine).get_foreign_keys(table)
        if fk["constrained_columns"] == ["arena_challenge_id"]
    }
    assert referred == {
        ("battle", "fk_battle_arena_challenge"): "arena_challenge",
        ("arena_rating", "fk_arena_rating_arena_challenge"): "arena_challenge",
    }


def test_launch_leaves_the_challenges_tables_untouched(before_launch, alembic_cfg):
    before = {table: _count(table) for table in CHALLENGE_TABLES}

    _upgrade(alembic_cfg)

    assert {table: _count(table) for table in CHALLENGE_TABLES} == before == {table: 1 for table in CHALLENGE_TABLES}


@pytest.mark.parametrize("table", ["arena_challenge", "battle", "arena_rating", "arena_model"])
def test_after_launch_the_arena_tables_match_the_models(before_launch, alembic_cfg, table):
    """Compared at head: the per-Arena Challenge pool migration after launch
    dropped ``arena_model.enabled``."""
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.upgrade(alembic_cfg, "head")

    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if f"'{table}'" in repr(d) or f"table=<{table}>" in repr(d)] == []


def test_downgrade_restores_the_temporary_name_and_empty_template_arena_tables(before_launch, alembic_cfg):
    from alembic import command

    _upgrade(alembic_cfg)
    command.downgrade(alembic_cfg, _previous_revision(alembic_cfg))

    assert TEMPLATE_ARENA_TABLES <= _tables()
    assert {table: _count(table) for table in TEMPLATE_ARENA_TABLES} == {table: 0 for table in TEMPLATE_ARENA_TABLES}
    assert _rows("SELECT id FROM arena_challenge_next") == [(ARENA_CHALLENGE_ID,)]
    assert _count("battle") == 1


def test_upgrading_a_database_create_all_already_made_changes_nothing(app, alembic_cfg):
    """A fresh database built by create_all already has the final tables; the
    migration has nothing to drop or rename."""
    from alembic import command

    command.stamp(alembic_cfg, _previous_revision(alembic_cfg))

    _upgrade(alembic_cfg)

    assert GONE_TABLES & _tables() == set()
    assert {"arena_challenge", "battle", "arena_rating"} <= _tables()
